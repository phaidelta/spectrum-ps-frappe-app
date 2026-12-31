import html
import re

import frappe
from frappe import _

from spectrum_ps.chat.sender_roles import staff_role, with_role
from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.config.twilio_templates import TEMPLATE_REACH_OUT_MESSAGE, get_template_id
from spectrum_ps.context_managers import as_user
from spectrum_ps.integrations.twilio import send_whatsapp_message, send_whatsapp_template_message
from spectrum_ps.logger import get_logger, log_error
from spectrum_ps.messaging import (
	CUSTOMER_DOCTYPE,
	REALTOR_DOCTYPE,
	get_inactive_sales_order_by_raven_channel,
	get_party_active_sales_order,
	get_party_display_name,
	get_party_role_label,
	get_sales_order_by_raven_channel,
	get_sales_order_parties,
	get_sales_order_realtors,
	set_active_sales_order,
)
from spectrum_ps.utils import post_ticket_system_message
from spectrum_ps.whatsapp_context import (
	location_persistent_action,
	location_plain_text,
	location_title,
	whatsapp_quote_for_raven_message,
	whatsapp_quote_for_text,
)
from spectrum_ps.whatsapp_media import MEDIA_LINK_TTL_SECONDS, get_public_media_url, is_image

logger = get_logger()

_TAG_RE = re.compile(r"<[^>]*>")


def _clean(value: str) -> str:
	"""Raven stores message text as HTML; strip it down to plain text."""
	return html.unescape(_TAG_RE.sub("", value or "")).strip()


def _get_sales_order_and_recipients(doc):
	"""Resolve a Raven channel to its Sales Order, the order's customer, and its linked realtors.

	Staff can only message the customer in their active Sales Order's channel. Realtors usually have
	several open tickets, so they are not blocked here; see `send_outbound_whatsapp`.
	"""
	sales_order = get_sales_order_by_raven_channel(doc.channel_id)
	if not sales_order:
		return None, None, []

	customer = frappe.get_doc(CUSTOMER_DOCTYPE, sales_order.customer)
	active_sales_order = customer.custom_active_sales_order
	if active_sales_order and active_sales_order != sales_order.name:
		frappe.throw(
			_("Cannot send a message in Sales Order {0}; Customer {1} has active Sales Order {2}.").format(
				sales_order.name, customer.name, active_sales_order
			)
		)

	realtors = [
		frappe.get_doc(REALTOR_DOCTYPE, realtor)
		for realtor in get_sales_order_realtors(frappe.get_doc("Sales Order", sales_order.name))
	]

	return sales_order, customer, realtors


FORWARDED_MESSAGE_TYPES = ("Text", "Image", "File")
"""Raven message types forwarded to WhatsApp. Images and files go as WhatsApp attachments."""


def _message_type(doc) -> str:
	return doc.get("message_type") or "Text"


def _is_staff_message(doc) -> bool:
	"""A message typed by staff in Raven, not one that came from WhatsApp or a bot."""
	# Loop guards: never send back anything that came from WhatsApp
	if frappe.flags.get("in_whatsapp_webhook"):
		return False
	if doc.get("is_bot_message") or doc.get("bot"):
		return False
	if _message_type(doc) not in FORWARDED_MESSAGE_TYPES:
		return False
	return bool(doc.channel_id)


def format_whatsapp_body(sender_label: str, text: str | None, quote: str | None = None) -> str:
	"""`*Sender*:` and the text on the next line, or just `*Sender*` above an attachment with no caption.

	A reply puts its `quote` line (`> Name: original text`) between the sender and the text, since
	Twilio cannot send a WhatsApp reply that quotes the original message itself.
	"""
	lines = [quote] if quote else []
	if text:
		lines.append(text)
	if lines:
		return "*{sender}*:\n{body}".format(sender=sender_label, body="\n".join(lines))
	return "*{sender}*".format(sender=sender_label)


def reach_out_template(
	sender_label: str, text: str | None, file_url: str | None = None, location=None
) -> dict:
	"""Template used when the 24-hour window is closed.

	An attachment is not in the template; it is held and sent when the customer taps continue.
	WhatsApp templates cannot carry a location pin, so a location goes as its map link.
	The template ID comes from Spectrum PS Ticket Settings. It is only needed when the window turns
	out to be closed, so an empty one is not logged here but when the fallback is needed (see
	`send_message_with_fallback`).
	"""
	if file_url:
		sent = _("sent an image") if is_image(file_url) else _("sent a file")
		text = f"{text} ({sent})" if text else sent
	if location:
		shared = _("shared a location: {0}").format(location_plain_text(location).removeprefix("📍 "))
		text = f"{text} ({shared})" if text else shared

	return {
		"content_sid": get_template_id(TEMPLATE_REACH_OUT_MESSAGE, log_missing=False),
		"content_variables": {
			"agent_name": sender_label,
			"agent_message": text or "",
		},
	}


def validate_outbound_whatsapp(doc, method=None):
	"""Prevent messages in a non-active Sales Order channel from being created."""
	if not _is_staff_message(doc):
		return
	# Raven inserts an upload as a File message first and attaches the file afterwards
	if _message_type(doc) == "Text" and not _clean(doc.get("text")):
		return

	_get_sales_order_and_recipients(doc)


def send_outbound_whatsapp(doc, method=None):
	"""Raven Message after_insert: forward admin/technician messages to the customer's and realtors' WhatsApp."""
	if not _is_staff_message(doc):
		return
	if _message_type(doc) != "Text" and not doc.get("file"):
		return  # Raven attaches an upload's file after inserting it; see send_outbound_whatsapp_attachment

	_forward_staff_message(doc)


def send_outbound_whatsapp_attachment(doc, method=None):
	"""Raven Message on_update: forward an uploaded image or file once Raven has attached it."""
	if not _is_staff_message(doc) or _message_type(doc) == "Text" or not doc.get("file"):
		return

	before = doc.get_doc_before_save()
	if before is None or before.get("file"):
		return  # new messages are handled by send_outbound_whatsapp; the file was already sent

	_forward_staff_message(doc)


def _note_inactive_ticket_channel(doc):
	"""Staff wrote in the channel of a Closed or cancelled ticket: say in the channel that it went nowhere."""
	order = get_inactive_sales_order_by_raven_channel(doc.channel_id)
	if not order:
		return  # not a Sales Order channel

	status = _("Cancelled") if order.docstatus == 2 else _(order.custom_ticket_status)
	post_ticket_system_message(
		order.name,
		_(
			"Ticket {0} is {1}, so this is an inactive channel. Messages here are not sent to WhatsApp."
		).format(order.name, status),
		event="inactive_channel",
	)


def _forward_staff_message(doc):
	body = _clean(doc.get("text"))
	file_url = doc.get("file") if _message_type(doc) != "Text" else None
	if not body and not file_url:
		return

	sales_order, customer, realtors = _get_sales_order_and_recipients(doc)
	if not sales_order:
		_note_inactive_ticket_channel(doc)
		return  # not an active Sales Order channel, ignore

	sender = frappe.get_doc("User", doc.owner)
	# `Name (Technician)` / `Name (Administrator)`, the same role the chat apps show for this ticket
	sender_name = with_role(
		sender.first_name or sender.full_name or sender.name, staff_role(sender.name, sales_order.name)
	)
	# A reply in Raven quotes the message it answers, since WhatsApp can't show it as a reply
	quote = whatsapp_quote_for_raven_message(doc.get("linked_message")) if doc.get("is_reply") else None
	body_ = format_whatsapp_body(sender_name, body, quote)
	template = reach_out_template(sender_name, body, file_url)

	# The customer only gets here when this is (or can become) their active Sales Order.
	# A realtor's replies go to whichever ticket last messaged them, so this becomes their active one.
	recipients = [customer, *realtors]
	for recipient in recipients:
		if get_party_active_sales_order(recipient) != sales_order.name:
			set_active_sales_order(recipient, sales_order.name)

		# Send in a background job so Raven stays fast and a Twilio error
		# can never roll back the admin's message.
		frappe.enqueue(
			"spectrum_ps.spectrum_ps.doc_events.raven_message.deliver_to_whatsapp",
			queue="short",
			enqueue_after_commit=True,
			message_id=doc.name,
			sales_order=sales_order.name,
			customer=recipient.name,
			party_doctype=recipient.doctype,
			body=body_,
			template=template,
			file_url=file_url,
		)


def whatsapp_party_label(party) -> str:
	"""How a Customer or Realtor is named on the other parties' WhatsApp: `Name (Customer)` or `Name (Realtor)`."""
	return f"{get_party_display_name(party)} ({get_party_role_label(party.doctype)})"


def relay_whatsapp_message_to_parties(sales_order_name: str, sender, messages: list):
	"""Forward what one party sent on WhatsApp to the WhatsApp of every other party on the order.

	Everyone on the Sales Order (its Customer and all its Realtors) is in one group conversation.
	`sender` is the Customer or Realtor document who wrote. `messages` are the Raven messages their
	WhatsApp message became, each with `name`, `text` and `file`, and optionally `location` (sent on
	as a location pin), `reply_to` or `quoted_text` (quoted above the text). Realtors are switched to this order so
	their reply comes back here. The customer is skipped when another order is their active one, the
	same rule that stops staff messaging them from a non-active ticket.
	"""
	if not messages:
		return

	sales_order = frappe.get_doc("Sales Order", sales_order_name)
	label = whatsapp_party_label(sender)
	quotes = {
		message.get("name"): whatsapp_quote_for_raven_message(message.get("reply_to"))
		or whatsapp_quote_for_text(message.get("quoted_text"))
		for message in messages
		if message.get("reply_to") or message.get("quoted_text")
	}

	for party_doctype, party in get_sales_order_parties(sales_order):
		if (party_doctype, party) == (sender.doctype, sender.name):
			continue

		recipient = frappe.get_doc(party_doctype, party)
		active_sales_order = get_party_active_sales_order(recipient)
		if active_sales_order != sales_order.name:
			if party_doctype == CUSTOMER_DOCTYPE and active_sales_order:
				logger.info(
					"Not relaying to Customer %s: their active Sales Order is %s, not %s",
					party,
					active_sales_order,
					sales_order.name,
				)
				continue
			set_active_sales_order(recipient, sales_order.name)

		for message in messages:
			text = _clean(message.get("text"))
			file_url = message.get("file")
			location = message.get("location")
			frappe.enqueue(
				"spectrum_ps.spectrum_ps.doc_events.raven_message.deliver_to_whatsapp",
				queue="short",
				enqueue_after_commit=True,
				message_id=message.get("name"),
				sales_order=sales_order.name,
				customer=party,
				party_doctype=party_doctype,
				body=format_whatsapp_body(label, text, quotes.get(message.get("name"))),
				template=reach_out_template(label, text, file_url, location),
				file_url=file_url,
				location=dict(location) if location else None,
			)


def deliver_template_message_to_whatsapp(
	template_id, customer, content_variables, sales_order, message_id, party_doctype="Customer", **kwargs
):
	"""Background job: send an approved WhatsApp template through Twilio.

	`customer` is the recipient's document name and `party_doctype` its doctype (Customer or Realtor).
	"""

	if not template_id:
		log_error(
			title="WhatsApp template: no template id passed",
			message=f"Customer: {customer}\nSale Order: {sales_order}",
		)
		return

	if not customer:
		log_error(
			title="WhatsApp template: no customer passed",
			message=f"Template: {template_id}\n Sales Order: {sales_order}",
		)
		return

	# TODO need to add technician to teh key?
	key = f"spectrum_ps:template_out:{sales_order or customer}:{party_doctype}:{customer}:{template_id}:{message_id}"
	if frappe.cache.get_value(key):
		return  # already delivered

	mobile = (frappe.db.get_value(party_doctype, customer, "mobile_no") or "").strip()

	if not mobile:
		log_error(
			title=f"WhatsApp template: {party_doctype.lower()} has no mobile_no",
			message=f"{party_doctype}: {customer}\nSales Order: {sales_order}\nTemplate:{template_id}",
		)
		return

	logger.info(
		f"Sending WhatsApp template {template_id} to {party_doctype} {customer} with mobile no. {mobile}"
	)

	try:
		sid = send_whatsapp_template_message(
			to=mobile, content_sid=template_id, content_variables=content_variables
		)
	except Exception:
		log_error(title=f"WhatsApp template failed: {template_id}", message=frappe.get_traceback())
		return

	frappe.cache.set_value(key, sid, expires_in_sec=86400)
	if sid:
		record_outbound_message(
			message_id,
			customer,
			party_doctype,
			f"WhatsApp template: {template_id}",
			sid,
			sales_order=sales_order,
		)


def deliver_to_whatsapp(
	message_id,
	sales_order,
	customer,
	body: str | None = None,
	template: dict | None = None,
	file_url: str | None = None,
	party_doctype: str = "Customer",
	location: dict | None = None,
):
	"""Background job: send the message (and its attachment or location, if any) through Twilio.

	`customer` is the recipient's document name and `party_doctype` its doctype (Customer or Realtor).
	A `location` goes as a WhatsApp location pin named `<sender>: <place>`. The sent message's SID is
	recorded in the outbound queue against `message_id`, so a WhatsApp reply to it can be linked to
	the Raven message.
	"""

	key = f"spectrum_ps:raven_out:{message_id}:{party_doctype}:{customer}"
	if frappe.cache.get_value(key):
		return  # already delivered

	mobile = (frappe.db.get_value(party_doctype, customer, "mobile_no") or "").strip()

	if not mobile:
		log_error(
			title=f"Raven → WhatsApp: {party_doctype.lower()} has no mobile_no",
			message=f"{party_doctype}: {customer}\nSales Order: {sales_order}",
		)
		return

	media_url = None
	if file_url:
		media_url = get_public_media_url(file_url)
		if not media_url:
			log_error(
				title="Raven → WhatsApp: attachment could not be shared",
				message=f"File: {file_url}\nMessage: {message_id}\n{party_doctype}: {customer}",
			)

	def hold_attachment():
		# Outside the 24-hour window only the reach-out template ("<name> sent an image") goes out.
		# The attachment is sent once the customer taps its continue button.
		hold_pending_attachment(customer, media_url, body, party_doctype)

	logger.info(f"Sending WhatsApp message to {party_doctype} {customer} with mobile no. {mobile}")

	persistent_action = None
	if location:
		# A location message's text is the pin's name; WhatsApp shows it without formatting
		persistent_action = location_persistent_action(location)
		sender = (body or "").split("\n", 1)[0].strip("*: ")
		body = f"{sender}: {location_title(location)}" if sender else location_title(location)

	try:
		sid = send_whatsapp_message(
			to=mobile,
			body=body,
			template=template,
			media_url=media_url,
			on_template_fallback=hold_attachment if media_url else None,
			persistent_action=persistent_action,
		)
	except Exception:
		log_error(
			title="Raven → WhatsApp failed",
			message=frappe.get_traceback(),
		)
		return

	frappe.cache.set_value(key, sid, expires_in_sec=86400)
	if sid:
		record_outbound_message(message_id, customer, party_doctype, body, sid, sales_order=sales_order)


def record_outbound_message(
	message_id: str,
	recipient: str,
	recipient_type: str,
	body: str | None,
	sid: str,
	sales_order: str | None = None,
):
	"""Log a message sent to WhatsApp with its Twilio SID, so a reply to it finds its Raven message."""
	try:
		frappe.get_doc(
			{
				"doctype": "Customer Message Outbound Queue",
				"recipient_type": recipient_type,
				"recipient": recipient,
				"message": body,
				"status": "Sent",
				"raven_message": message_id if frappe.db.exists("Raven Message", message_id) else None,
				"message_sid": sid,
				"sales_order": sales_order,
			}
		).insert(ignore_permissions=True)
	except Exception:
		log_error(
			title="Raven → WhatsApp: sent message could not be logged",
			message=f"Message: {message_id}\nSID: {sid}\n{frappe.get_traceback()}",
		)


PENDING_ATTACHMENTS_CACHE_PREFIX = "spectrum_ps:pending_whatsapp_attachments:"


def hold_pending_attachment(customer: str, media_url: str, body: str | None, party_doctype: str = "Customer"):
	"""Keep an attachment that could not be sent because the 24-hour window was closed.

	Held for as long as the media link works. `send_pending_attachments` sends them after the
	customer taps the reach-out template's continue button.
	"""
	key = f"{PENDING_ATTACHMENTS_CACHE_PREFIX}{party_doctype}:{customer}"
	pending = frappe.cache.get_value(key) or []
	pending.append({"media_url": media_url, "body": body})
	frappe.cache.set_value(key, pending, expires_in_sec=MEDIA_LINK_TTL_SECONDS)


def send_pending_attachments(customer: str, party_doctype: str = "Customer"):
	"""Background job: send a Customer's or Realtor's held attachments, now that they have replied."""
	key = f"{PENDING_ATTACHMENTS_CACHE_PREFIX}{party_doctype}:{customer}"
	pending = frappe.cache.get_value(key) or []
	frappe.cache.delete_value(key)
	if not pending:
		return

	mobile = (frappe.db.get_value(party_doctype, customer, "mobile_no") or "").strip()
	if not mobile:
		log_error(
			title=f"WhatsApp held attachments: {party_doctype.lower()} has no mobile_no",
			message=f"{party_doctype}: {customer}",
		)
		return

	for item in pending:
		try:
			send_whatsapp_message(to=mobile, body=item.get("body"), media_url=item.get("media_url"))
		except Exception:
			log_error(
				title="WhatsApp held attachment failed",
				message=f"{party_doctype}: {customer}\n{frappe.get_traceback()}",
			)
