import frappe
from frappe import _

from spectrum_ps.config import TEMPLATE_SALES_INVOICE, get_template_id
from spectrum_ps.logger import log_error
from spectrum_ps.utils import (
	enqueue_outbound_sales_order_whatsapp_template,
	get_document_pdf_link,
	post_ticket_system_message,
)


def on_sales_invoice_submit(doc, method=None):
	"""Invoice submitted: send the customer their invoice link on WhatsApp."""
	if doc.is_return:
		return

	try:
		_send_invoice_message(doc)
	except Exception:
		log_error(
			title="WhatsApp invoice message failed to queue",
			message=f"Sales Invoice: {doc.name}\n{frappe.get_traceback()}",
		)


def _send_invoice_message(doc):
	sales_order = next((row.sales_order for row in doc.items if row.sales_order), None)
	if not sales_order:
		frappe.log(f"Sales Invoice `{doc.name}` has no Sales Order on its items; skipping customer message")
		return

	template_id = get_template_id(TEMPLATE_SALES_INVOICE, f"Sales Invoice: {doc.name}")
	if not template_id:
		return

	customer_name = frappe.db.get_value("Customer", doc.customer, "customer_name") or doc.customer

	template_params = {
		"customer_name": customer_name,
		"invoice_number": doc.name,
		"order_id": sales_order,
		"invoice_download_link": get_document_pdf_link(doc),
	}

	# The delivery job looks the phone number up by Customer ID, not by display name
	enqueue_outbound_sales_order_whatsapp_template(
		sales_order,
		doc.customer,
		f"{doc.name}-Sale-Invoice-Generated-Message",
		template_id,
		template_params,
	)
	post_ticket_system_message(
		sales_order,
		_('WhatsApp notification "Invoice {0} created" sent to {1} (Customer).').format(
			doc.name, customer_name
		),
		event="whatsapp_notification",
	)
