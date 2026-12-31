import frappe
from frappe import _
from frappe.utils import cint, formatdate, get_fullname

from spectrum_ps.config.free_form_messages import (
	TICKET_DETAILS_MESSAGE,
	TICKET_DETAILS_NOTES_LINE,
	TICKET_DETAILS_TECHNICIAN_LINE,
)
from spectrum_ps.logger import log_error
from spectrum_ps.utils import get_cached_doc_or_none
from spectrum_ps.whatsapp_context import location_raven_html, quoted_raven_html
from spectrum_ps.whatsapp_media import attach_file_to_message, is_image, save_inbound_media

from .exceptions import NoActiveSalesOrdersException
from .messaging import (
	get_active_sales_order_for_party,
	get_parties_by_whatsapp,
	get_party_sales_order_names,
)


def get_customer_recent_so(party):
	"""The Sales Order a Customer or Realtor is talking about: their active one, else their latest one."""
	if (active_so := get_active_sales_order_for_party(party)) is not None:
		return frappe.get_doc("Sales Order", active_so.name)

	party_orders = get_party_sales_order_names(party.doctype, party.name)
	if not party_orders:
		return None

	try:
		return frappe.get_last_doc("Sales Order", {"name": ["in", party_orders]})
	except frappe.DoesNotExistError:
		pass


def get_raven_channel_and_sales_order(sender_phone: str):
	"""Resolve WhatsApp sender -> Customer or Realtor -> active Sales Order -> Raven Channel.

	Returns `(channel_id, sales_order_name, party)`, where `party` is the Customer or Realtor document.
	When the number belongs to both a Customer and a Realtor, the first with an active Sales Order wins
	(the Customer is checked first).
	"""
	parties = get_parties_by_whatsapp(sender_phone)

	for party in parties:
		if (so := get_active_sales_order_for_party(party)) is not None:
			break
	else:
		raise NoActiveSalesOrdersException(parties[0])

	channel_id = so.custom_raven_channel
	if not channel_id:
		# TODO: Log it properly. This error gets sent to Twilio
		frappe.throw(_("Sales Order {0} has no Raven Channel.").format(so.name))

	return channel_id, so.name, party


def send_bot_message(bot, channel_id: str, text: str | None = None, file: str | None = None, reply_to=None):
	"""Post as the bot, optionally as a Raven reply to `reply_to` (a Raven Message in the same channel).

	Raven's `RavenBot.send_message` cannot make a reply, so a reply is inserted the same way it does,
	with `is_reply` and `linked_message` set. Raven fills `replied_message_details` on insert.
	"""
	if not reply_to:
		kwargs = {"channel_id": channel_id, "text": text}
		if file:
			kwargs["file"] = file
		return bot.send_message(**kwargs)

	message_type = "Text"
	if file:
		message_type = "Image" if is_image(file) else "File"

	doc = frappe.get_doc(
		{
			"doctype": "Raven Message",
			"channel_id": channel_id,
			"text": text,
			"message_type": message_type,
			"file": file,
			"is_bot_message": 1,
			"bot": bot.raven_user,
			"is_reply": 1,
			"linked_message": reply_to,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def post_whatsapp_message_to_channel(
	bot, channel_id: str, form_data, body: str, location=None, reply=None
) -> list:
	"""Post an inbound WhatsApp message into the ticket channel through the sender's bot.

	Each attachment becomes its own Raven Image or File message, the first carrying the text as its
	caption. Text without attachments is one Text message, and a shared `location` is a Text message
	with a map link. `reply` (from `get_inbound_reply`) makes the first message a Raven reply to the
	message it answers, or quotes the original's text when that is not in the channel.

	Returns the posted messages as dicts with `name`, `text` (the sender's own text, for relaying),
	`file`, `location`, `reply_to` and `quoted_text`, in order. Only the first carries the reply.
	"""
	posted = []
	failed = 0
	message_sid = form_data.get("MessageSid")
	reply = reply or frappe._dict()

	def post(text, file=None, raven_text=None, location=None):
		first = not posted
		reply_to = reply.get("raven_message") if first else None
		quoted_text = reply.get("quoted_text") if first and not reply_to else None
		raven_text = raven_text if raven_text is not None else text
		if quoted_text:
			raven_text = quoted_raven_html(quoted_text) + (raven_text or "")

		message_id = send_bot_message(bot, channel_id, text=raven_text, file=file, reply_to=reply_to)
		entry = frappe._dict(name=message_id, text=text, file=file)
		if location:
			entry.location = location
		if reply_to:
			entry.reply_to = reply_to
		if quoted_text:
			entry.quoted_text = quoted_text
		posted.append(entry)
		return message_id

	for index in range(cint(form_data.get("NumMedia"))):
		media_url = form_data.get(f"MediaUrl{index}")
		if not media_url:
			continue

		try:
			file_doc = save_inbound_media(
				media_url, form_data.get(f"MediaContentType{index}"), message_sid, index
			)
		except Exception:
			failed += 1
			log_error(
				title="WhatsApp → Raven: attachment download failed",
				message=f"Message: {message_sid}\nMedia: {media_url}\n{frappe.get_traceback()}",
			)
			continue

		caption = body if not posted else None
		message_id = post(caption, file=file_doc.file_url)
		attach_file_to_message(file_doc, message_id)

	if location:
		post(None, raven_text=location_raven_html(location), location=location)

	text = None if posted else body
	if failed:
		note = _("({0} attachment(s) could not be received)").format(failed)
		text = f"{text} {note}" if text else note

	if text:
		post(text)

	return posted


# What customers and realtors see as the ticket status. The technician is only announced to them once
# they accept (see `handle_accepted`), so an assigned-but-not-accepted ticket still reads as received.
CUSTOMER_STATUS_LABELS = {
	"New": "Received",
	"Assigned": "Received",
	"Accepted": "Technician assigned",
}

# Statuses in which the customer is not told who the technician is
STATUSES_WITHOUT_TECHNICIAN = {"New", "Assigned", "Cancelled"}

MAX_NOTES_LENGTH = 300


def _get_ticket_technician(so) -> str | None:
	"""Full name of the ticket's assigned technician: the first `_assign` user, else an item's technician."""
	assignees = frappe.parse_json(getattr(so, "_assign", None) or "[]") or []
	technician = assignees[0] if assignees else None

	if not technician:
		technician = next(
			(item.custom_assigned_technician for item in so.items if item.get("custom_assigned_technician")),
			None,
		)

	return get_fullname(technician) if technician else None


def _format_address(address_doc) -> str:
	if address_doc is None:
		return ""

	return ", ".join(
		part
		for part in (
			address_doc.address_line1,
			address_doc.address_line2,
			address_doc.city,
			address_doc.state,
			address_doc.pincode,
			address_doc.country,
		)
		if part
	)


def get_ticket_details_message(so) -> str:
	"""The "Show more" reply: a customer-appropriate summary of the Sales Order (ticket)."""
	customer_address = getattr(so, "customer_address", None)
	address_doc = get_cached_doc_or_none("Address", customer_address) if customer_address else None

	status = getattr(so, "custom_ticket_status", None) or ""
	transaction_date = getattr(so, "transaction_date", None)

	optional_lines = ""
	if status not in STATUSES_WITHOUT_TECHNICIAN and (technician := _get_ticket_technician(so)):
		optional_lines += TICKET_DETAILS_TECHNICIAN_LINE.format(technician=technician)

	if notes := (getattr(so, "custom_notes", None) or "").strip():
		if len(notes) > MAX_NOTES_LENGTH:
			notes = notes[: MAX_NOTES_LENGTH - 1].rstrip() + "…"
		optional_lines += TICKET_DETAILS_NOTES_LINE.format(notes=notes)

	return TICKET_DETAILS_MESSAGE.format(
		order_id=getattr(so, "name", None) or "details",
		status=CUSTOMER_STATUS_LABELS.get(status, status) or "-",
		service_type=" / ".join(item.item_name for item in so.items if item.item_name) or "-",
		location=_format_address(address_doc) or "-",
		requested_on=formatdate(transaction_date) if transaction_date else "-",
		optional_lines=optional_lines,
	)


SUPPORT_SHOW_MORE_MESSAGE = (
	"Sorry! We could not identify the ticket for this Show More request. "
	"Please contact support for help."
)


def resolve_sales_order_from_original_sid(form_data, party) -> frappe.Document | None:
	"""Resolve the exact Sales Order referenced by an original WhatsApp message SID."""
	original_sid = (form_data.get("OriginalRepliedMessageSid") or "").strip()
	if not original_sid:
		return None

	sales_order_name = frappe.db.get_value(
		"Customer Message Outbound Queue",
		{
			"message_sid": original_sid,
			"recipient_type": party.doctype,
			"recipient": party.name,
		},
		"sales_order",
	)
	if not sales_order_name:
		return None

	try:
		return frappe.get_doc("Sales Order", sales_order_name)
	except frappe.DoesNotExistError:
		return None
	except Exception:
		log_error(
			title="WhatsApp Show More: Sales Order could not be retrieved",
			message=f"Original SID: {original_sid}\nSales Order: {sales_order_name}\n{frappe.get_traceback()}",
		)
		return None


# Customer Bot
def handle_incoming_message(form_data, customer) -> str | None:
	"""Answer button taps directly. `customer` is the sender: a Customer or a Realtor document."""
	if (btn_action := form_data.get("ButtonPayload")) is not None:
		match btn_action:
			# The customer greeting and the realtor greeting (`realtor_greetings`) both offer "Show more"
			case "btn_order_greet_show_more" | "btn_realtor_greet_show_more":
				sales_order = resolve_sales_order_from_original_sid(form_data, customer)
				if sales_order is not None:
					return get_ticket_details_message(sales_order)
				return SUPPORT_SHOW_MORE_MESSAGE
			case "btn_order_technician_assigned_continue":
				return ""
			case "btn_reach_out_continue":
				# The window is open again: send any images or files held back while it was closed
				frappe.enqueue(
					"spectrum_ps.spectrum_ps.doc_events.raven_message.send_pending_attachments",
					queue="short",
					enqueue_after_commit=True,
					customer=customer.name,
					party_doctype=customer.doctype,
				)
				return ""
