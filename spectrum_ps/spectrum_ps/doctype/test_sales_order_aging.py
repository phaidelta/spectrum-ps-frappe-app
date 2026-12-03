import json
from pathlib import Path
from unittest.mock import patch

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
	def matches(self, doc, open_todo=False):
		"""Evaluate the condition as Frappe does, with or without an open ToDo (assignment) for the ticket."""
		queries = []

		def exists(doctype, filters=None, *args, **kwargs):
			queries.append((doctype, filters))
			return "TODO-1" if open_todo else None

		with patch.object(frappe.db, "exists", side_effect=exists):
			result = bool(frappe.safe_eval(aging_notification()["condition"], None, get_context(doc)))

		for doctype, filters in queries:
			self.assertEqual(doctype, "ToDo")
			self.assertEqual(
				filters, {"reference_type": "Sales Order", "reference_name": doc.name, "status": "Open"}
			)
		return result

	def test_runs_daily_three_days_after_creation(self):
		notification = aging_notification()
		self.assertEqual(notification["event"], "Days After")
		self.assertEqual(notification["date_changed"], "creation")
		self.assertEqual(notification["days_in_advance"], 3)
		self.assertEqual(notification["condition_type"], "Python")

	def test_condition_does_not_read_underscore_fields(self):
		# Frappe's safe_eval rejects attributes starting with "_" (e.g. doc._assign / doc.get("_assign"))
		self.assertNotIn("_assign", aging_notification()["condition"])

	def test_unassigned_new_ticket_matches(self):
		self.assertTrue(self.matches(ticket(name="TKT-AGING-1")))
		self.assertTrue(self.matches(ticket(name="TKT-AGING-1", docstatus=1)))

	def test_assigned_moved_on_or_cancelled_ticket_does_not_match(self):
		self.assertFalse(self.matches(ticket(name="TKT-AGING-1"), open_todo=True))
		self.assertFalse(self.matches(ticket(name="TKT-AGING-1", custom_ticket_status="Assigned")))
		self.assertFalse(self.matches(ticket(name="TKT-AGING-1", docstatus=2)))
