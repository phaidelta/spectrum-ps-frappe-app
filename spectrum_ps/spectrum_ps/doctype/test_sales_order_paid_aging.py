import json
from pathlib import Path

import frappe
from frappe.email.doctype.notification.notification import get_context
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doc_events import ticket_payment

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
STAMP_PAID_ON = "spectrum_ps.spectrum_ps.doc_events.ticket_payment.stamp_paid_on"


def paid_aging_notification():
	notifications = json.loads((FIXTURES / "notification.json").read_text())
	return next(n for n in notifications if n["name"] == "Sales Order Paid Aging")


def ticket(**values):
	doc = frappe.new_doc("Sales Order")
	doc.update({"custom_ticket_status": "Paid", "docstatus": 1, **values})
	return doc


class FakeSalesOrder(frappe._dict):
	def __init__(self, before=None, **fields):
		super().__init__(**fields)
		self._before = before

	def get_doc_before_save(self):
		return self._before


class TestSalesOrderPaidAging(IntegrationTestCase):
	def matches(self, doc):
		return bool(frappe.safe_eval(paid_aging_notification()["condition"], None, get_context(doc)))

	def test_runs_a_day_after_the_ticket_became_paid(self):
		notification = paid_aging_notification()
		self.assertEqual(notification["event"], "Minutes After")
		self.assertEqual(notification["document_type"], "Sales Order")
		self.assertEqual(notification["datetime_changed"], "custom_paid_on")
		self.assertEqual(notification["minutes_offset"], 24 * 60)
		roles = {r["receiver_by_role"] for r in notification["recipients"]}
		self.assertIn("System Manager", roles)

	def test_paid_on_field_is_stored_after_submit(self):
		field = next(
			f
			for f in json.loads((FIXTURES / "custom_field.json").read_text())
			if f["name"] == "Sales Order-custom_paid_on"
		)
		self.assertEqual(field["fieldtype"], "Datetime")
		self.assertEqual(field["allow_on_submit"], 1)
		self.assertEqual(field["no_copy"], 1)

	def test_paid_ticket_matches(self):
		self.assertTrue(self.matches(ticket()))

	def test_moved_on_or_cancelled_ticket_does_not_match(self):
		self.assertFalse(self.matches(ticket(custom_ticket_status="Closed")))
		self.assertFalse(self.matches(ticket(custom_ticket_status="Completed")))
		self.assertFalse(self.matches(ticket(docstatus=2)))

	def test_stamp_runs_before_every_ticket_save(self):
		hooks = frappe.get_hooks("doc_events")["Sales Order"]
		self.assertIn(STAMP_PAID_ON, hooks["before_save"])
		self.assertIn(STAMP_PAID_ON, hooks["before_update_after_submit"])

	def test_moving_to_paid_stamps_the_time(self):
		doc = FakeSalesOrder(
			before=frappe._dict(custom_ticket_status="Completed"), custom_ticket_status="Paid"
		)
		ticket_payment.stamp_paid_on(doc)
		self.assertTrue(doc.custom_paid_on)

	def test_staying_paid_keeps_the_original_time(self):
		doc = FakeSalesOrder(
			before=frappe._dict(custom_ticket_status="Paid"),
			custom_ticket_status="Paid",
			custom_paid_on="2026-12-01 10:00:00",
		)
		ticket_payment.stamp_paid_on(doc)
		self.assertEqual(doc.custom_paid_on, "2026-12-01 10:00:00")

	def test_other_statuses_are_not_stamped(self):
		doc = FakeSalesOrder(before=frappe._dict(custom_ticket_status="Paid"), custom_ticket_status="Closed")
		ticket_payment.stamp_paid_on(doc)
		self.assertIsNone(doc.get("custom_paid_on"))
