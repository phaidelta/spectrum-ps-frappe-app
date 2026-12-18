import json
import mimetypes
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, cint, get_url, nowdate, validate_email_address
from frappe.utils.oauth import (
	SignupDisabledError,
	get_email,
	get_oauth2_authorize_url,
	get_user_record,
	update_oauth_user,
)
from twilio.twiml.messaging_response import MessagingResponse
from werkzeug.wrappers import Response

from spectrum_ps.customer_bot import (
	get_raven_channel_and_sales_order,
	handle_incoming_message,
	post_whatsapp_message_to_channel,
)
from spectrum_ps.logger import log_error
from spectrum_ps.spectrum_ps.doc_events.raven_message import relay_whatsapp_message_to_parties
from spectrum_ps.spectrum_ps.doc_events.sales_order import add_party_bot_to_channel
from spectrum_ps.utils import normalize_phone
from spectrum_ps.whatsapp_context import get_inbound_location, get_inbound_reply, location_plain_text
from spectrum_ps.whatsapp_media import get_file_for_media_token

from .config import ALLOWED_PROVIDERS, INACTIVE_TICKET_STATUSES
from .exceptions import NoActiveSalesOrdersException, NonExistentCustomerError
from .integrations.twilio import check_webhook_signature
from .logger import get_logger

if TYPE_CHECKING:
	from frappe.core.doctype.user.user import User

logger = get_logger()


def _json(value):
	"""Frappe passes nested JSON as dicts or as strings depending on the content type."""
	return frappe.parse_json(value) if isinstance(value, str) else value


def _require(data, *keys, label):
	missing = [k for k in keys if not data.get(k)]
	if missing:
		frappe.throw(f"{label}: missing required fields(s): {', '.join(missing)}")


def _clean_source(value) -> str:
	"""Redirect source compare without surrounding spaces or slashes, ignore case."""
	return (value or "").strip().strip("/").lower()


def _validate_website_url(url: str) -> str:
	cleaned = (url or "").strip().rstrip("/")
	try:
		parsed = urlsplit(cleaned)
		_ = parsed.port  # raises ValueError for invalid port
	except ValueError:
		frappe.throw(_("Invalid website URL configured: '{0}'").format(url))

	if (
		parsed.scheme not in {"http", "https"}
		or not parsed.netloc
		or parsed.username
		or parsed.password
		or parsed.fragment
	):
		frappe.throw(_("Invalid website URL configured: '{0}'").format(url))

	return cleaned


def _get_website_url(redirect_source: str = "website-redirect") -> str | None:
	expected_source = _clean_source(redirect_source)
	website_settings = frappe.get_cached_doc("Website Settings")
	for row in website_settings.get("route_redirects") or []:
		target = str(row.target or "").strip()
		if _clean_source(row.source) == expected_source and target:
			return _validate_website_url(target)

	frappe.logger().warning(
		"Website URL is not configured: no '%s' row with a target under Website Settings > Redirects",
		expected_source,
	)
	return None


def _build_website_url(path: str = "") -> str | None:
	if path:
		parts = urlsplit(path)
		if parts.scheme or parts.netloc or ".." in parts.path.split("/"):
			frappe.throw(_("Invalid path for website URL: '{0}'").format(path))

	base = _get_website_url()
	if not base:
		return None
	if not path:
		return base
	return urljoin(f"{base}/", path.lstrip("/"))


def _add_sent_outbound_queue(recipient=None, message: str | None = None, recipient_type: str = "Customer"):
	doc = frappe.get_doc(
		{
			"doctype": "Customer Message Outbound Queue",
			"recipient_type": recipient_type,
			"recipient": recipient,
			"message": message,
			"status": "Sent",
		}
	)
	doc.insert(ignore_permissions=True)


def _get_social_redirect_url() -> str:
	redirect_url = frappe.conf.get("social_login_redirect_url")

	if not isinstance(redirect_url, str) or not redirect_url.strip():
		frappe.throw("Social login redirect URL is not configured")

	redirect_url = redirect_url.strip()
	parsed = urlsplit(redirect_url)

	if (
		parsed.scheme not in {"http", "https"}
		or not parsed.netloc
		or parsed.username
		or parsed.password
		or parsed.fragment
	):
		frappe.throw("Invalid social login redirect URL")

	return redirect_url


def _is_missing_client_secret(error: ValidationError, provider: str) -> bool:
	return str(error) == (f"Password not found for Social Login Key {provider} client_secret")


@frappe.whitelist(allow_guest=True)
def get_social_login_urls() -> dict[str, str]:
	redirect_url = _get_social_redirect_url()
	social_login_urls: dict[str, str] = {}

	for provider in sorted(ALLOWED_PROVIDERS):
		try:
			social_login_urls[provider] = get_oauth2_authorize_url(
				provider,
				redirect_url,
			)
		except ValidationError as error:
			if _is_missing_client_secret(error, provider):
				logger.warning(
					"Skipping social login provider '%s': client secret is not configured",
					provider,
				)
				continue

			raise

	return social_login_urls


def get_login_with_email_link_ratelimit() -> int:
	return frappe.get_system_settings("rate_limit_email_link_login") or 5


def _generate_temporary_login_link(email: str, expiry: int):
	assert isinstance(email, str)

	key = frappe.generate_hash()
	frappe.cache.set_value(f"one_time_login_key:{key}", email, expires_in_sec=expiry * 60)

	return get_url(
		f"/api/method/spectrum_ps.api.login_via_key?key={key}",
		allow_header_override=False,
	)


def _get_mail_group_recipients(email_group: str):
	# Fetch members from mailing group
	members = frappe.get_all(
		"Email Group Member", filters={"email_group": email_group, "unsubscribed": 0}, pluck="email"
	)
	return members


def _notify_admin(doc, email_group: str):
	recipients = _get_mail_group_recipients(email_group)

	if not recipients:
		logger.warning(f"There are no recipients present in the Email group `{email_group}`.")
		return

	try:
		frappe.sendmail(
			recipients=recipients,
			expose_recipients="header",
			reply_to=doc.email_id,
			subject=f"New Inquiry {doc.name} from {doc.user_name}",
			message=(
				f"<p><b>Name:</b> {frappe.utils.escape_html(doc.user_name)}</p>"
				f"<p><b>Email:</b> {frappe.utils.escape_html(doc.email_id)}</p>"
				f"<p><b>Phone:</b> {frappe.utils.escape_html(doc.phone_no)}</p>"
				f"<p><b>Message:</b></p>"
				f"<p>{frappe.utils.escape_html(doc.message).replace(chr(10), '<br>')}</p>"
			),
			reference_doctype=doc.doctype,
			reference_name=doc.name,
			delayed=True,
		)
	except Exception:
		log_error(title="Contact Us: admin email failed", message=frappe.get_traceback())


@frappe.whitelist(allow_guest=True, methods=["POST"])
def contact_us(user_name, email_id, phone_no, message):
	"""Allows Guest users to to raise enquiry"""

	EMAIL_GROUP = "Customer Inquiry"

	if not validate_email_address(email_id):
		frappe.throw("Invalid email address")

	if not message or len(message.strip()) < 10:
		frappe.throw("Message is too short")

	if len(message.strip()) > 2000:
		frappe.throw("Message is too long")

	doc = frappe.get_doc(
		{
			"doctype": "Customer Inquiry",
			"user_name": user_name,
			"email_id": email_id,
			"phone_no": phone_no,
			"message": message,
		}
	)
	doc.insert(ignore_permissions=True)

	_notify_admin(doc, EMAIL_GROUP)

	doc.submit()

	return {"status": "success", "name": doc.name}


@frappe.whitelist(allow_guest=True, methods=["GET"])
# @rate_limit(limit=get_login_with_email_link_ratelimit, seconds=60 * 60)
def login_via_key(key: str):
	"""
	Accept a previously generated login key (sent to the user) and login, then
	redirect to the home page
	"""

	cache_key = f"one_time_login_key:{key}"
	email = frappe.cache.get_value(cache_key)

	# TODO: Implement phone number authentication

	if email:
		# TODO: Should this be removed? This immediately invalidates the key, so it becomes one-time use.
		# Instead, just directly redirect to the home page
		# frappe.cache.delete_value(cache_key)

		# TODO: Defaults change?
		data = {
			"email": email,
			"first_name": email,
			"last_name": "",
			"sub": email,  # user_id_property
		}

		# Allow to be logged in as this user
		frappe.log(f"Logging in with `{email}`")
		return login_website_user(data)

	frappe.respond_as_web_page(
		_("Not Permitted"),
		_("The link you trying to login is invalid or expired."),
		http_status_code=403,
		indicator_color="red",
	)


@frappe.whitelist(allow_guest=True, methods=["POST"])
# @rate_limit(limit=get_login_with_email_link_ratelimit, seconds=60 * 60)
def send_customer_email_login_link(email: str):
	try:
		expiry = frappe.get_system_settings("login_with_email_link_expiry") or 10
		link = _generate_temporary_login_link(email, expiry)

		app_name = (
			frappe.get_website_settings("app_name") or frappe.get_system_settings("app_name") or _("Frappe")
		)

		subject = _("Login To {0}").format(app_name)
		frappe.log(f"Sending mail to {email} with subject {subject}")

		# Send E-mail to the given address
		mail_queue = frappe.sendmail(
			subject=subject,
			recipients=email,
			template="login_with_email_link",
			args={"link": link, "minutes": expiry, "app_name": app_name},
			with_container=True,
			# TODO: This param is new in v16.35
			# wrapper="templates/emails/auth_email.html",
			now=True,
		)
		frappe.log(f"Mail to {email} in queue with queue id {mail_queue.name}")

		return {"status": "ok", "email_queue": mail_queue.name}

	except frappe.DoesNotExistError:
		frappe.clear_messages()
	except frappe.OutgoingEmailError:
		frappe.clear_messages()
		frappe.log_error(title="Login link email could not be sent", message=frappe.get_traceback())
	except Exception:
		frappe.clear_messages()
		frappe.log_error(
			title="Login link generation failed unexpectedly",
			message=frappe.get_traceback(),
		)

	frappe.throw(f"Failed to send email to address {email}")


def login_website_user(
	data: dict | str,
	*,
	provider: str | None = None,
):
	"""
	Utility method to get / create a new website user using email address, and log-in with it (no credentials)
	"""

	if isinstance(data, str):
		data = json.loads(data)

	# All user emails are stored as lowercase, but OAuth provider could have it in mixed case.
	# We pass the email as-is to LoginManager, which could result in a session with an incorrect email.
	user = get_email(data).lower()

	if not user:
		frappe.respond_as_web_page(
			_("Invalid Request"),
			_("Please ensure that your profile has an email address"),
		)
		return

	try:
		if update_oauth_user(user, data, provider) is False:
			return

	except SignupDisabledError:
		return frappe.respond_as_web_page(
			"Signup is Disabled",
			"Sorry. Signup from Website is disabled.",
			success=False,
			http_status_code=403,
		)

	frappe.db.commit()

	# Only allow Website users. Show error (and admin redirect link) page
	# NOTE: this is re-fetched as `update_oauth_user` does not return the new user instance.
	this_user: User = get_user_record(user, data, provider)
	frappe.log(f"This user: {this_user}, type: {this_user.user_type}")

	if this_user.user_type != "Website User":
		# Show error as user is overprivileged, and ask to use admin portal instead
		return frappe.respond_as_web_page(
			_("Not Permitted"),
			_(
				"You are trying to log in using an administrator account. This portal is restricted to website users only. Please use the Administrator portal to log in instead."
			),
			http_status_code=403,
			indicator_color="red",
			primary_action="/admin-redirect",
			primary_label="Open Admin portal",
		)

	# Success path
	frappe.local.login_manager.login_as(user)
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = "/website-redirect"


# TODO: Fix Security Vulnerability Broken Access Control - IDOR - for authenticated users
@frappe.whitelist(allow_guest=True)
def active_orders_count(customer_id: str | None):
	"""Gets the count of active Sales Orders for the given customer"""

	return frappe.db.count(
		"Sales Order",
		filters={
			"customer": customer_id,
			"docstatus": ["<", 2],
			"custom_ticket_status": ["not in", INACTIVE_TICKET_STATUSES],
		},
	)


CUSTOMER_CREATE_FIELDS = ("customer_name", "customer_type", "email_id", "gender")
"""Customer fields the API may set, as the FastAPI service (spectrum-ps-api) did"""


def _phone_or_throw(phone, label: str) -> str:
	try:
		return normalize_phone(phone)
	except ValueError as e:
		frappe.throw(_("{0} is invalid: {1}").format(label, str(e)))


def _find_customer_by_phone(phone, raw_phone=None):
	"""Find a Customer by mobile number.

	Also matches the number as it was sent, since Customers created by the FastAPI service were
	stored without normalisation.
	"""
	variants = [phone]
	if isinstance(raw_phone, str) and raw_phone.strip():
		variants.append(raw_phone.strip())

	return frappe.db.get_value(
		"Customer",
		{"mobile_no": ["in", list(dict.fromkeys(variants))]},
		"name",
	)


def _create_customer_with_contact(details: dict, phone: str) -> str:
	"""Create a Customer and make sure it has a primary Contact. Returns the Customer name."""

	customer_data = {field: details[field] for field in CUSTOMER_CREATE_FIELDS if details.get(field)}
	if not customer_data.get("customer_name"):
		customer_data["customer_name"] = " ".join(
			part for part in (details.get("first_name"), details.get("last_name")) if part
		)
	customer_data["mobile_no"] = phone

	customer_doc = frappe.get_doc({**customer_data, "doctype": "Customer"}).insert()
	customer = customer_doc.name

	# ERPNext creates the primary Contact itself when a new Customer has a mobile number or email.
	# Only create one here if it did not, so there is never a duplicate.
	if not frappe.db.get_value("Customer", customer, "customer_primary_contact"):
		frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": customer_data.get("customer_name") or customer,
				"email_id": customer_data.get("email_id"),
				"mobile_no": phone,
				"links": [{"link_doctype": "Customer", "link_name": customer}],
			}
		).insert()

	return customer


REALTOR_DOCTYPE = "Realtor"


def _realtor_details(realtor: dict) -> dict:
	"""Read realtor details from the request.

	Accepts the FastAPI `Realtor` shape (`realtorName`, `realtorCell`, `realtorEmail`) as well as
	Realtor-style keys (`realtor_name`, `mobile_no` or `phone`, `email_id`).
	"""
	return {
		"realtor_name": (realtor.get("realtor_name") or realtor.get("realtorName") or "").strip(),
		"phone": realtor.get("mobile_no") or realtor.get("phone") or realtor.get("realtorCell"),
		"email_id": (realtor.get("email_id") or realtor.get("realtorEmail") or "").strip() or None,
	}


def _find_realtor_by_phone(phone: str, raw_phone=None) -> str | None:
	"""Find a Realtor by mobile number (normalised, or as sent)."""
	variants = [phone]
	if isinstance(raw_phone, str) and raw_phone.strip():
		variants.append(raw_phone.strip())

	return frappe.db.get_value(REALTOR_DOCTYPE, {"mobile_no": ["in", list(dict.fromkeys(variants))]}, "name")


def _get_or_create_realtor(realtor: str | dict) -> dict:
	"""Resolve one realtor to a Sales Order realtors row (`Sales Order Linked Customers`).

	Pass either an existing Realtor ID, or details with at least a phone (and a name when they are
	new), in the FastAPI `Realtor` shape (`realtorName`, `realtorCell`, `realtorEmail`) or with Realtor
	keys (`realtor_name`, `mobile_no`/`phone`, `email_id`). Realtors are unique by mobile number: the
	Realtor with that number is reused (and the email is added to their emails if it is new), otherwise
	a new one is created. The row keeps the email given for this order, so communication about this
	order uses it, and the details sent as `realtor_information`.

	Realtors are created and updated without a permission check: they only exist for the Sales Order
	being created in the same request, whose own insert checks permissions and rolls everything back.
	"""

	if isinstance(realtor, str):
		if not frappe.db.exists(REALTOR_DOCTYPE, realtor):
			frappe.throw(_("Realtor {0} does not exist.").format(realtor))
		return {"link": realtor}

	if not isinstance(realtor, dict):
		frappe.throw(_("Each realtor must be a Realtor ID or an object with realtor details"))

	details = _realtor_details(realtor)
	phone = _phone_or_throw(details["phone"], _("Realtor phone"))
	email = details["email_id"]

	name = _find_realtor_by_phone(phone, details["phone"])
	if name:
		realtor_doc = frappe.get_doc(REALTOR_DOCTYPE, name)
		if realtor_doc.add_email(email):
			realtor_doc.save(ignore_permissions=True)
	else:
		if not details["realtor_name"]:
			frappe.throw(_("A realtor name is required to create a new realtor"))
		realtor_doc = frappe.get_doc(
			{
				"doctype": REALTOR_DOCTYPE,
				"realtor_name": details["realtor_name"],
				"mobile_no": phone,
				"email_id": email,
			}
		).insert(ignore_permissions=True)

	return {
		"link": realtor_doc.name,
		"email_id": email or realtor_doc.email_id,
		"realtor_information": json.dumps(realtor),
	}


@frappe.whitelist(methods=["POST"])
def get_or_create_realtor(realtor: str | dict) -> dict:
	"""Find (by mobile number) or create a Realtor and return the Sales Order realtors row for it.

	Used by the admin UI when it creates a ticket. Same rules as `create_sales_order`'s `realtor`.
	"""
	if not frappe.has_permission(REALTOR_DOCTYPE, "create"):
		frappe.throw(_("Not permitted to create realtors"), frappe.PermissionError)

	return _get_or_create_realtor(_parse_realtor(realtor))


def _parse_realtor(value):
	"""`realtor` may arrive as a JSON string (object or list) or as a plain Realtor ID."""
	if isinstance(value, str):
		try:
			return frappe.parse_json(value)
		except ValueError:
			return value.strip()
	return value


def _get_realtor_rows(realtor) -> list[dict]:
	"""Accept one realtor or a list of them and return realtor rows, one per Realtor (first one wins)."""

	if not realtor:
		return []

	rows = []
	seen = set()
	for item in realtor if isinstance(realtor, list) else [realtor]:
		row = _get_or_create_realtor(item)
		if row["link"] in seen:
			continue
		seen.add(row["link"])
		rows.append(row)

	return rows


def _get_order_email(customer_details: dict) -> str | None:
	"""The customer email given with an order, if it is a valid address."""
	email = (customer_details.get("email_id") or customer_details.get("email") or "").strip()
	return email if email and validate_email_address(email) else None


@frappe.whitelist(methods=["POST"])
def create_sales_order(
	customer: str | None = None,
	customer_details: dict | None = None,
	customer_address: str | None = None,
	custom_address: dict | None = None,
	realtor: str | dict | list | None = None,
	order: dict | None = None,
	transaction_date: str | None = None,
	delivery_date: str | None = None,
):
	customer_details = _json(customer_details) or {}
	custom_address = _json(custom_address) or {}
	realtor = _parse_realtor(realtor)
	order = frappe._dict(_json(order) or {})

	_require(order, "order_type", "items", label="order")

	if not customer:
		if not customer_details:
			frappe.throw(_("Either customer or customer_details is required"))

		phone = _phone_or_throw(customer_details.get("phone"), _("customer_details.phone"))

		existing_customer = _find_customer_by_phone(phone, customer_details.get("phone"))
		if existing_customer:
			frappe.throw(f"Customer {existing_customer} already exists with this phone number: '{phone}'.")

		customer = _create_customer_with_contact(customer_details, phone)

	else:
		if not frappe.db.exists("Customer", customer):
			frappe.throw(f"Customer {customer} does not exist.")

	if (customer_address or "").lower() == "custom":
		if not custom_address:
			frappe.throw(_("custom_address is required when customer_address is 'custom'"))
		address = frappe.get_doc(
			{
				**custom_address,
				"doctype": "Address",
				"links": [{"link_doctype": "Customer", "link_name": customer}],
			}
		).insert()
		customer_address = address.name

	realtors = _get_realtor_rows(realtor)

	transaction_date = transaction_date or nowdate()
	delivery_date = delivery_date or add_days(transaction_date, 7)

	# The email given with this order is the one emails about it go to (Notifications use
	# `contact_email`), even when an existing customer's contact has another one. ERPNext only fills
	# `contact_email` from the contact when it is empty.
	order_email = _get_order_email(customer_details)

	so = frappe.get_doc(
		{
			"doctype": "Sales Order",
			"custom_priority": "Low",
			"custom_ticket_status": "New",
			"order_type": order["order_type"],
			# spectrum-ps-api sends `custom_notes`; accept `notes` too
			"custom_notes": order.get("notes") or order.get("custom_notes"),
			"customer": customer,
			"customer_address": customer_address,
			"transaction_date": transaction_date,
			"delivery_date": delivery_date,
			"items": order["items"],
			"custom_other_linked_customers": realtors,
			**({"contact_email": order_email} if order_email else {}),
		}
	).insert()

	return so.as_dict()


def _log_rejected_webhook(signature_check):
	"""Write a rejected Twilio webhook call to the Error Log, with why and which URLs were tried.

	The request is rolled back after the PermissionError, so the Error Log is inserted deferred
	(Frappe writes it shortly after). Never logs the auth token, signature or message values.
	"""
	lines = [signature_check.reason, ""]
	for label, value in signature_check.details.items():
		if isinstance(value, dict):
			value = ", ".join(f"{k}: {v or '(none)'}" for k, v in value.items())
		elif isinstance(value, list):
			value = ", ".join(value) or "(none)"
		lines.append(f"{label}: {value}")
	try:
		log_error(title="Twilio webhook rejected", message="\n".join(lines), defer_insert=True)
	except Exception:
		logger.exception("Could not log rejected Twilio webhook: %s", signature_check.reason)
	# The generic API error logger need not log this request again
	frappe.flags.spectrum_ps_api_error_logged = True


# nosemgrep: frappe-semgrep-rules.rules.security.guest-whitelisted-method -- Twilio webhook; authenticity enforced by check_webhook_signature below
@frappe.whitelist(allow_guest=True, methods=["POST"])
def whatsapp_webhook(*args, **kwargs):
	"""Receive Twilio WhatsApp messages and route them to the customer's Raven channel."""

	request_url = getattr(frappe.request, "url", "") if frappe.request else ""
	form = frappe.form_dict or {}

	signature_check = check_webhook_signature(form, request_url)
	if not signature_check.valid:
		_log_rejected_webhook(signature_check)
		frappe.throw(_("Invalid Twilio signature"), frappe.PermissionError)
	if (
		signature_check.matched_url
		and signature_check.matched_url != signature_check.details["URLs tried"][0]
	):
		logger.warning(
			"Twilio webhook signature matched %s only; a proxy in front is not passing X-Forwarded-Proto",
			signature_check.matched_url,
		)

	sender = (form.get("From") or "").strip()
	# profile_name = (form.get("ProfileName") or sender).strip()
	body = (form.get("Body") or "").strip()
	message_sid = form.get("MessageSid")

	if not sender:
		frappe.throw(_("Missing WhatsApp sender"))

	num_media = cint(form.get("NumMedia"))
	location = get_inbound_location(form)
	if not body and not num_media and not location:
		return Response(str(MessagingResponse()), content_type="application/xml")

	try:
		inbound_msg_doc = frappe.new_doc("Customer Message Inbound Queue")
		inbound_msg_doc.mobile_no = sender
		inbound_msg_doc.message_sid = message_sid
		inbound_msg_doc.payload = dict(form)

		try:
			channel_id, so_name, customer = get_raven_channel_and_sales_order(sender)

			inbound_msg_doc.sender_type = customer.doctype
			inbound_msg_doc.sender = customer.name
			inbound_msg_doc.message = "\n".join(
				part
				for part in (
					body,
					location_plain_text(location) if location else None,
					_("({0} attachment(s))").format(num_media) if num_media and not body else None,
				)
				if part
			)

			# Directly handle the request
			if (response := handle_incoming_message(form, customer)) is not None:
				_add_sent_outbound_queue(
					recipient=customer.name, message=response, recipient_type=customer.doctype
				)
				twiml = MessagingResponse()
				if len(response) > 0:
					twiml.message(response)
				return Response(str(twiml), content_type="application/xml")

			frappe.flags.in_whatsapp_webhook = True
			try:
				# The sender is the order's Customer or one of its Realtors; each posts through their
				# own bot, which may not be in the channel yet (e.g. a realtor linked before this existed)
				bot = frappe.get_doc("Raven Bot", add_party_bot_to_channel(customer, channel_id))
				posted = post_whatsapp_message_to_channel(
					bot,
					channel_id,
					form,
					body,
					location=location,
					reply=get_inbound_reply(form, channel_id),
				)
				if posted:
					inbound_msg_doc.raven_message = posted[0].name
			finally:
				frappe.flags.in_whatsapp_webhook = False

			# Everyone else on the order (the customer and realtors) sees it on their WhatsApp too
			try:
				relay_whatsapp_message_to_parties(so_name, customer, posted)
			except Exception:
				log_error(
					title="WhatsApp relay to other parties failed",
					message=f"Sales Order: {so_name}\nSender: {customer.name}\n{frappe.get_traceback()}",
				)

			return Response(str(MessagingResponse()), content_type="application/xml")

		finally:
			inbound_msg_doc.insert(ignore_permissions=True)

	except NonExistentCustomerError as ex:
		logger.info(
			"Got a non-existent customer message from `%s`, message: `%s`\nlog message: %s"
			% (sender, body, str(ex))
		)

		# TODO: Use Redirect URL instead of hardcoding
		website_url = _get_website_url()

		if website_url:
			message_content = f"Hi! Welcome to Spectrum PS.\nYou can visit our website at {website_url} and create an order."
		else:
			message_content = "Hi! Welcome to Spectrum PS.\nYou can visit our website to create an order."

		_add_sent_outbound_queue(
			recipient=None,
			message=message_content,
		)

		# TODO: Handle this by sending notification to Admin

		twiml = MessagingResponse()
		twiml.message(message_content)
		return Response(str(twiml), content_type="application/xml")

	except NoActiveSalesOrdersException as ex:
		logger.info("Phone number `%s` messaged us with no active Sales Order" % sender)

		# TODO: Use Redirect URL instead of hardcoding
		website_url = _get_website_url()
		if website_url:
			message_content = f"Hi! You don't seem to have any active orders.\nYou can visit our website at {website_url} and create an order."
		else:
			message_content = (
				"Hi You don't seem to have any active orders.\nPlease visit our website and create an order."
			)

		_add_sent_outbound_queue(
			recipient=ex.customer.name,
			message=message_content,
			recipient_type=ex.customer.doctype,
		)

		twiml = MessagingResponse()
		twiml.message(message_content)
		return Response(str(twiml), content_type="application/xml")


# nosemgrep: frappe-semgrep-rules.rules.security.guest-whitelisted-method -- Twilio fetches outbound WhatsApp attachments here; access needs a random, expiring token
@frappe.whitelist(allow_guest=True, methods=["GET"])
def whatsapp_media(token: str):
	"""Serve a private file to Twilio for an outbound WhatsApp attachment.

	The token comes from `spectrum_ps.whatsapp_media.get_public_media_url` and expires.
	"""
	file_doc = get_file_for_media_token(token)
	if not file_doc:
		raise frappe.PermissionError(_("This link is invalid or has expired."))

	content_type = mimetypes.guess_type(file_doc.file_name or "")[0] or "application/octet-stream"
	return Response(
		file_doc.get_content(),
		content_type=content_type,
		headers={
			"Content-Disposition": f'inline; filename="{(file_doc.file_name or "file").replace(chr(34), "")}"'
		},
	)
