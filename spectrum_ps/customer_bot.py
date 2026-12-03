import frappe
from frappe import _
from frappe.utils import cint

from spectrum_ps.config.free_form_messages import TICKET_DETAILS_MESSAGE
from spectrum_ps.utils import get_cached_doc_or_none
from spectrum_ps.whatsapp_media import attach_file_to_message, save_inbound_media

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


def post_whatsapp_message_to_channel(bot, channel_id: str, form_data, body: str) -> list:
	"""Post an inbound WhatsApp message into the ticket channel through the sender's bot.

	Each attachment becomes its own Raven Image or File message, the first carrying the text as its
	caption. Text without attachments is one Text message. Returns the posted messages as dicts with
	`name`, `text` and `file`, in order.
	"""
	posted = []
	failed = 0
	message_sid = form_data.get("MessageSid")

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
			frappe.log_error(
				title="WhatsApp → Raven: attachment download failed",
				message=f"Message: {message_sid}\nMedia: {media_url}\n{frappe.get_traceback()}",
			)
			continue

		caption = body if not posted else None
		message_id = bot.send_message(channel_id=channel_id, text=caption, file=file_doc.file_url)
		attach_file_to_message(file_doc, message_id)
		posted.append(frappe._dict(name=message_id, text=caption, file=file_doc.file_url))

	text = None if posted else body
	if failed:
		note = _("({0} attachment(s) could not be received)").format(failed)
		text = f"{text} {note}" if text else note

	if text:
		message_id = bot.send_message(channel_id=channel_id, text=text)
		posted.append(frappe._dict(name=message_id, text=text, file=None))

	return posted


# Customer Bot
def handle_incoming_message(form_data, customer) -> str | None:
	"""Answer button taps directly. `customer` is the sender: a Customer or a Realtor document."""
	if (btn_action := form_data.get("ButtonPayload")) is not None:
		match btn_action:
			# The customer greeting and the realtor greeting (`realtor_greetings`) both offer "Show more"
			case "btn_order_greet_show_more" | "btn_realtor_greet_show_more":
				# TODO: Handle this better. For now I'm just getting the most recent SO.
				# What we can actually do is get which message is the reply,
				# find it in the outbound list, and use the referenced doc of that.
				if (latest_so := get_customer_recent_so(customer)) is not None:
					address_doc = (
						get_cached_doc_or_none("Address", latest_so.customer_address)
						if latest_so.customer_address is not None
						else None
					)

					work_type = " / ".join(item.item_name for item in latest_so.items if item.item_name)

					address = (
						", ".join(
							part
							for part in (
								address_doc.address_line1,
								address_doc.city,
								address_doc.state,
								address_doc.country,
							)
							if part
						)
						if address_doc is not None
						else ""
					)

					return TICKET_DETAILS_MESSAGE.format(
						service_type=work_type,
						location=address,
					)
				else:
					# TODO: This should not happen
					return "Sorry! You currently don't have any active Tickets. If this is a mistake, please contact us."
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
