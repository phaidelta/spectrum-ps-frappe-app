import json
from pathlib import Path

import frappe
from frappe.email.doctype.notification.notification import get_context
from frappe.tests import IntegrationTestCase

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "notification.json"


def aging_notification():
	return next(n for n in json.loads(FIXTURE.read_text()) if n["name"] == "Sales Order Aging")


def ticket(**values):
	doc = frappe.new_doc("Sales Order")
	doc.update({"custom_ticket_status": "New", "docstatus": 0, **values})
	return doc


class TestSalesOrderAging(IntegrationTestCase):
	def matches(self, doc):
		return bool(frappe.safe_eval(aging_notification()["condition"], None, get_context(doc)))

	def test_runs_daily_three_days_after_creation(self):
		notification = aging_notification()
		self.assertEqual(notification["event"], "Days After")
		self.assertEqual(notification["date_changed"], "creation")
		self.assertEqual(notification["days_in_advance"], 3)
		self.assertEqual(notification["condition_type"], "Python")

	def test_condition_does_not_read_underscore_fields(self):
		# Frappe's safe_eval rejects attributes starting with "_" (e.g. doc._assign / doc.get("_assign"))
		self.assertNotIn("_assign", aging_notification()["condition"])

	def test_new_ticket_matches(self):
		# Assigning a technician moves a New ticket to Assigned, so New means unassigned
		self.assertTrue(self.matches(ticket()))
		self.assertTrue(self.matches(ticket(docstatus=1)))

	def test_assigned_moved_on_or_cancelled_ticket_does_not_match(self):
		self.assertFalse(self.matches(ticket(custom_ticket_status="Assigned")))
		self.assertFalse(self.matches(ticket(custom_ticket_status="Accepted")))
		self.assertFalse(self.matches(ticket(docstatus=2)))
