import re
from urllib.parse import urlencode

import frappe

from spectrum_ps.logger import log_error
from spectrum_ps.short_links import create_short_link


def get_doc_or_none(*args, **kwargs):
	try:
		return frappe.get_doc(*args, **kwargs)
	except frappe.DoesNotExistError:
		pass


def get_cached_doc_or_none(*args, **kwargs):
	try:
		return frappe.get_cached_doc(*args, **kwargs)
	except frappe.DoesNotExistError:
		pass


def normalize_phone(phone_number):
	"""Normalise a phone number to `+<country code><digits>`, defaulting to +1. Raises ValueError."""
	if not isinstance(phone_number, str):
		raise ValueError("Invalid phone number")

	raw = phone_number.strip()
	if not raw:
		raise ValueError("Invalid phone number: value cannot be empty")

	if raw.startswith("+"):
		parts = re.match(r"^\+(\d{1,4})[\s-]+(.+)$", raw)
		if parts:
			code, rest = parts.groups()
			digits = re.sub(r"\D", "", rest)
		else:
			all_digits = re.sub(r"\D", "", raw[1:])
			if not (7 <= len(all_digits) <= 15):
				raise ValueError(f"Invalid phone number length: '{phone_number}")
			if len(all_digits) > 10:
				code = all_digits[:-10]
				digits = all_digits[-10:]
			else:
				code = "1"
				digits = all_digits
	else:
		code = "1"
		digits = re.sub(r"\D", "", raw)

	if not digits:
		raise ValueError(f"Invalid phone number: no digits found in '{phone_number}'")

	if not code or not (7 <= len(digits) <= 15):
		raise ValueError(f"Invalid phone number: '{phone_number}'")

	return f"+{code}{digits}"


def enqueue_outbound_sales_order_whatsapp_template(
	sales_order_name, customer_name, message_id, template_id, content_variables, party_doctype="Customer"
):
	"""
	Small helper method to create an outbound message using Twilio template specifically for Sales Order messages

	`customer_name` is the recipient's document name; `party_doctype` says whether it is a Customer or a Realtor.
	"""

	frappe.enqueue(
		"spectrum_ps.spectrum_ps.doc_events.raven_message.deliver_template_message_to_whatsapp",
		queue="short",
		enqueue_after_commit=True,
		# Parameters
		message_id=message_id,
		sales_order=sales_order_name,
		customer=customer_name,
		party_doctype=party_doctype,
		template_id=template_id,
		content_variables=content_variables,
	)


def get_document_pdf_link(doc) -> str:
	"""Short link to a document's PDF that opens without logging in.

	Redirects (see `spectrum_ps.short_links`) to `download_pdf` with a Frappe Document Share Key, which it
	accepts as `key`. The key expires after the System Settings "Document Share Key Expiry" (90 days by default).
	"""
	params = urlencode({"doctype": doc.doctype, "name": doc.name, "key": doc.get_document_share_key()})
	return create_short_link(f"/api/method/frappe.utils.print_format.download_pdf?{params}")


def post_ticket_system_message(sales_order_name: str, text: str, event: str | None = None):
	"""Post a Raven System message in a Sales Order's channel, e.g. to note a WhatsApp notification.

	Never raises: a missing channel or a Raven error must not block the event that is being noted.
	"""
	try:
		channel = frappe.db.get_value("Sales Order", sales_order_name, "custom_raven_channel")
		if not channel or not frappe.db.exists("Raven Channel", channel):
			return

		frappe.get_doc(
			{
				"doctype": "Raven Message",
				"channel_id": channel,
				"message_type": "System",
				"text": text,
				"json": frappe.as_json({"event": event, "sales_order": sales_order_name}),
			}
		).insert(ignore_permissions=True)
	except Exception:
		log_error(
			title="Ticket system message failed",
			message=f"Sales Order: {sales_order_name}\nText: {text}\n{frappe.get_traceback()}",
		)
