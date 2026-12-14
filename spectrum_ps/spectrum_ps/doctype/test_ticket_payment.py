from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doc_events import ticket_payment


def make_payment(references=(), **extra):
	fields = {
		"name": "ACC-PAY-0001",
		"payment_type": "Receive",
		"party_type": "Customer",
		"party": "CUST-0001",
		"references": [frappe._dict(reference_doctype=dt, reference_name=name) for dt, name in references],
	}
	return frappe._dict({**fields, **extra})


class FakeSalesOrder(frappe._dict):
	def __init__(self, before=None, **fields):
		super().__init__(**fields)
		self._before = before

	def get_doc_before_save(self):
		return self._before


class TestTicketPaymentTriggers(IntegrationTestCase):
	def test_payment_for_an_invoice_checks_its_tickets(self):
		doc = make_payment([("Sales Invoice", "ACC-SINV-0001"), ("Sales Order", "TKT-0002")])
		with (
			patch.object(ticket_payment.frappe, "get_all", return_value=["TKT-0001", "TKT-0002"]),
			patch.object(ticket_payment.frappe, "enqueue") as enqueue,
		):
			ticket_payment.on_payment_entry_submit(doc)

		self.assertEqual([c.kwargs["sales_order"] for c in enqueue.call_args_list], ["TKT-0001", "TKT-0002"])
		self.assertTrue(all(c.kwargs["enqueue_after_commit"] for c in enqueue.call_args_list))

	def test_payments_not_received_from_a_customer_are_ignored(self):
		for doc in (
			make_payment([("Sales Order", "TKT-0001")], payment_type="Pay"),
			make_payment([("Sales Order", "TKT-0001")], party_type="Supplier"),
		):
			with patch.object(ticket_payment.frappe, "enqueue") as enqueue:
				ticket_payment.on_payment_entry_submit(doc)
			self.assertFalse(enqueue.called)

	def test_moving_to_completed_checks_the_ticket(self):
		doc = FakeSalesOrder(
			before=frappe._dict(custom_ticket_status="Resolved"),
			name="TKT-0001",
			custom_ticket_status="Completed",
		)
		with patch.object(ticket_payment.frappe, "enqueue") as enqueue:
			ticket_payment.on_sales_order_update(doc)
		self.assertEqual(enqueue.call_args.kwargs["sales_order"], "TKT-0001")

	def test_other_saves_do_not_check(self):
		for doc in (
			FakeSalesOrder(
				before=frappe._dict(custom_ticket_status="Completed"),
				name="TKT-0001",
				custom_ticket_status="Completed",
			),
			FakeSalesOrder(
				before=frappe._dict(custom_ticket_status="Resolved"),
				name="TKT-0001",
				custom_ticket_status="On Hold",
			),
		):
			with patch.object(ticket_payment.frappe, "enqueue") as enqueue:
				ticket_payment.on_sales_order_update(doc)
			self.assertFalse(enqueue.called)


class TestMoveTicketToPaid(IntegrationTestCase):
	def _run(self, status="Completed", has_payment=True, fully_paid=True):
		with (
			patch.object(ticket_payment.frappe.db, "get_value", return_value=status),
			patch.object(ticket_payment, "has_submitted_payment", return_value=has_payment),
			patch.object(ticket_payment, "is_ticket_fully_paid", return_value=fully_paid),
			patch.object(ticket_payment.frappe, "get_doc", return_value="SO-DOC"),
			patch.object(ticket_payment, "apply_workflow") as apply,
			patch.object(ticket_payment, "post_ticket_system_message") as note,
		):
			moved = ticket_payment.move_ticket_to_paid_if_ready("TKT-0001")
		return moved, apply, note

	def test_completed_and_paid_ticket_moves_to_paid(self):
		moved, apply, note = self._run()
		self.assertTrue(moved)
		apply.assert_called_once_with("SO-DOC", "Payment")
		note.assert_called_once()

	def test_ticket_not_yet_completed_waits(self):
		for status in ("In Progress", "Resolved", "Paid"):
			moved, apply, _ = self._run(status=status)
			self.assertFalse(moved)
			self.assertFalse(apply.called)

	def test_partial_or_missing_payment_waits(self):
		for kwargs in ({"has_payment": False}, {"fully_paid": False}):
			moved, apply, _ = self._run(**kwargs)
			self.assertFalse(moved)
			self.assertFalse(apply.called)

	def test_workflow_error_is_logged(self):
		with (
			patch.object(ticket_payment.frappe.db, "get_value", return_value="Completed"),
			patch.object(ticket_payment, "has_submitted_payment", return_value=True),
			patch.object(ticket_payment, "is_ticket_fully_paid", return_value=True),
			patch.object(ticket_payment.frappe, "get_doc", return_value="SO-DOC"),
			patch.object(ticket_payment, "apply_workflow", side_effect=frappe.ValidationError),
			patch.object(ticket_payment, "post_ticket_system_message") as note,
			patch.object(ticket_payment.frappe, "log_error") as log_error,
		):
			self.assertFalse(ticket_payment.move_ticket_to_paid_if_ready("TKT-0001"))
		log_error.assert_called_once()
		self.assertFalse(note.called)

	def test_fully_paid_needs_an_invoice_with_nothing_outstanding(self):
		cases = [([], [], False), (["SINV-1"], [0], True), (["SINV-1", "SINV-2"], [0, 50], False)]
		for invoices, outstanding, expected in cases:
			with (
				patch.object(ticket_payment, "_get_ticket_invoices", return_value=invoices),
				patch.object(ticket_payment.frappe, "get_all", return_value=outstanding),
			):
				import inspect, sys
				print("DIAG", ticket_payment.frappe is frappe, sys.modules["frappe"] is frappe, ticket_payment.frappe.get_all, ticket_payment.flt, ticket_payment.is_ticket_fully_paid, inspect.getsourcefile(ticket_payment.is_ticket_fully_paid), ticket_payment.is_ticket_fully_paid.__globals__["frappe"] is frappe, ticket_payment.is_ticket_fully_paid.__globals__["frappe"].get_all, sys.modules[ticket_payment.__name__] is ticket_payment, ticket_payment._get_ticket_invoices("x"), flush=True)
				self.assertEqual(ticket_payment.is_ticket_fully_paid("TKT-0001"), expected)
