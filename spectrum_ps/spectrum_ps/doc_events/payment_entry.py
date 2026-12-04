import frappe
from frappe import _
from frappe.utils import fmt_money

from spectrum_ps.config import TEMPLATE_PAYMENT_RECEIVED
from spectrum_ps.logger import log_error
from spectrum_ps.utils import (
	enqueue_outbound_sales_order_whatsapp_template,
	get_document_pdf_link,
	post_ticket_system_message,
)


def on_payment_entry_submit(doc, method=None):
	"""Payment received from a customer: send them the payment receipt link on WhatsApp."""
	if doc.payment_type != "Receive" or doc.party_type != "Customer" or not doc.party:
		return

	try:
		_send_payment_message(doc)
	except Exception:
		log_error(
			title="WhatsApp payment message failed to queue",
			message=f"Payment Entry: {doc.name}\n{frappe.get_traceback()}",
		)


def _get_sales_order(doc) -> str | None:
	"""The ticket a payment is for: a Sales Order it references directly, else one on a paid invoice."""
	references = doc.get("references") or []

	for row in references:
		if row.reference_doctype == "Sales Order" and row.reference_name:
			return row.reference_name

	for row in references:
		if row.reference_doctype == "Sales Invoice" and row.reference_name:
			sales_order = frappe.db.get_value(
				"Sales Invoice Item",
				{"parent": row.reference_name, "sales_order": ["is", "set"]},
				"sales_order",
			)
			if sales_order:
				return sales_order

	return None


def _send_payment_message(doc):
	sales_order = _get_sales_order(doc)
	if not sales_order:
		frappe.log(f"Payment Entry `{doc.name}` is not linked to a Sales Order; skipping customer message")
		return

	if not TEMPLATE_PAYMENT_RECEIVED:
		log_error(
			title="WhatsApp payment message: template not configured",
			message=f"Set TEMPLATE_PAYMENT_RECEIVED in spectrum_ps/config/twilio_templates.py\n"
			f"Payment Entry: {doc.name}",
		)
		return

	customer_name = frappe.db.get_value("Customer", doc.party, "customer_name") or doc.party
	amount = fmt_money(doc.paid_amount, currency=doc.get("paid_from_account_currency"))

	enqueue_outbound_sales_order_whatsapp_template(
		sales_order,
		doc.party,
		f"{doc.name}-Payment-Received-Message",
		TEMPLATE_PAYMENT_RECEIVED,
		{
			"customer_name": customer_name,
			"amount": amount,
			"order_id": sales_order,
			"payment_link": get_document_pdf_link(doc),
		},
	)
	post_ticket_system_message(
		sales_order,
		_('WhatsApp notification "Payment of {0} received" sent to {1} (Customer).').format(
			amount, customer_name
		),
		event="whatsapp_notification",
	)
