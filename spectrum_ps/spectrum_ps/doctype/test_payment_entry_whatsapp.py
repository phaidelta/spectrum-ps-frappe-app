from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doc_events import payment_entry


def make_payment(references=(), **extra):
	fields = {
		"name": "ACC-PAY-0001",
		"payment_type": "Receive",
		"party_type": "Customer",
		"party": "CUST-0001",
		"paid_amount": 150,
		"paid_from_account_currency": "USD",
		"references": [frappe._dict(reference_doctype=dt, reference_name=name) for dt, name in references],
	}
	return frappe._dict({**fields, **extra})


class TestPaymentEntryWhatsApp(IntegrationTestCase):
	def _send(self, doc, template="HXPAY", sales_order_from_invoice=None):
		def get_value(doctype, *args, **kwargs):
			if doctype == "Sales Invoice Item":
				return sales_order_from_invoice
			return "Ann Lee"

		with (
			patch.object(payment_entry.frappe.db, "get_single_value", return_value=template),
			patch.object(payment_entry.frappe.db, "get_value", side_effect=get_value),
			patch.object(payment_entry, "fmt_money", return_value="$ 150.00"),
			patch.object(payment_entry, "get_document_pdf_link", return_value="https://x/pdf"),
			patch.object(payment_entry, "enqueue_outbound_sales_order_whatsapp_template") as enqueue,
			patch.object(payment_entry, "post_ticket_system_message") as note,
			patch.object(payment_entry.frappe, "log_error") as log_error,
		):
			payment_entry.on_payment_entry_submit(doc)
		return enqueue, note, log_error

	def test_payment_for_an_invoice_messages_the_customer(self):
		enqueue, note, _ = self._send(
			make_payment([("Sales Invoice", "ACC-SINV-0001")]), sales_order_from_invoice="TKT-0001"
		)

		args = enqueue.call_args.args
		self.assertEqual(
			args[:4], ("TKT-0001", "CUST-0001", "ACC-PAY-0001-Payment-Received-Message", "HXPAY")
		)
		self.assertEqual(
			args[4],
			{
				"customer_name": "Ann Lee",
				"amount": "$ 150.00",
				"order_id": "TKT-0001",
				"payment_link": "https://x/pdf",
			},
		)
		self.assertIn("Ann Lee (Customer)", note.call_args.args[1])

	def test_direct_sales_order_reference_wins(self):
		enqueue, _, _ = self._send(
			make_payment([("Sales Invoice", "ACC-SINV-0001"), ("Sales Order", "TKT-0002")]),
			sales_order_from_invoice="TKT-0001",
		)
		self.assertEqual(enqueue.call_args.args[0], "TKT-0002")

	def test_payments_not_received_from_a_customer_are_ignored(self):
		for doc in (
			make_payment([("Sales Order", "TKT-0001")], payment_type="Pay"),
			make_payment([("Sales Order", "TKT-0001")], party_type="Supplier"),
		):
			enqueue, _, _ = self._send(doc)
			self.assertFalse(enqueue.called)

	def test_payment_without_a_ticket_is_skipped(self):
		enqueue, note, _ = self._send(make_payment())
		self.assertFalse(enqueue.called)
		self.assertFalse(note.called)

	def test_missing_template_id_logs_and_skips(self):
		enqueue, note, log_error = self._send(make_payment([("Sales Order", "TKT-0001")]), template="")
		self.assertFalse(enqueue.called)
		self.assertFalse(note.called)
		log_error.assert_called_once()
