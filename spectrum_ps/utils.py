from urllib.parse import urlencode

import frappe
from frappe.utils import get_url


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


def enqueue_outbound_sales_order_whatsapp_template(
	sales_order_name, customer_name, message_id, template_id, content_variables
):
	"""
	Small helper method to create an outbound message using Twilio template specifically for Sales Order messages
	"""

	frappe.enqueue(
		"spectrum_ps.spectrum_ps.doc_events.raven_message.deliver_template_message_to_whatsapp",
		queue="short",
		enqueue_after_commit=True,
		# Parameters
		message_id=message_id,
		sales_order=sales_order_name,
		customer=customer_name,
		template_id=template_id,
		content_variables=content_variables,
	)


def get_document_pdf_link(doc) -> str:
	"""Link to a document's PDF that opens without logging in.

	Uses a Frappe Document Share Key, which `download_pdf` accepts as `key`. The key expires after the
	System Settings "Document Share Key Expiry" (90 days by default).
	"""
	params = urlencode({"doctype": doc.doctype, "name": doc.name, "key": doc.get_document_share_key()})
	return get_url(f"/api/method/frappe.utils.print_format.download_pdf?{params}")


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
		frappe.log_error(
			title="Ticket system message failed",
			message=f"Sales Order: {sales_order_name}\nText: {text}\n{frappe.get_traceback()}",
		)
