from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doc_events import sales_order

UPDATE_SALES_ORDER = "spectrum_ps.spectrum_ps.doc_events.sales_order.update_sales_order"


class FakeSalesOrder(frappe._dict):
	def __init__(self, before=None, **fields):
		super().__init__(**fields)
		self._before = before

	def get_doc_before_save(self):
		return self._before


def make_ticket(old_status, new_status):
	before = FakeSalesOrder(name="SO-0001", custom_ticket_status=old_status, docstatus=1)
	return FakeSalesOrder(before=before, name="SO-0001", custom_ticket_status=new_status, docstatus=1)


class TestSalesOrderStatusAfterSubmit(IntegrationTestCase):
	def test_status_handler_runs_on_save_and_after_submit(self):
		hooks = frappe.get_hooks("doc_events")["Sales Order"]
		self.assertIn(UPDATE_SALES_ORDER, hooks["on_update"])
		self.assertIn(UPDATE_SALES_ORDER, hooks["on_update_after_submit"])

	def test_accepted_on_submitted_ticket_messages_parties(self):
		with patch.object(sales_order, "handle_accepted") as accepted:
			sales_order.update_sales_order(make_ticket("Assigned", "Accepted"), "on_update_after_submit")
		accepted.assert_called_once()

	def test_completed_on_submitted_ticket_messages_parties_and_removes_technicians(self):
		with (
			patch.object(sales_order, "handle_completed") as completed,
			patch.object(sales_order, "remove_technicians_on_complete") as remove,
		):
			sales_order.update_sales_order(make_ticket("In Progress", "Completed"), "on_update_after_submit")
		completed.assert_called_once()
		remove.assert_called_once()

	def test_unchanged_status_sends_nothing(self):
		with (
			patch.object(sales_order, "handle_completed") as completed,
			patch.object(sales_order, "handle_accepted") as accepted,
		):
			sales_order.update_sales_order(make_ticket("Completed", "Completed"), "on_update_after_submit")
		completed.assert_not_called()
		accepted.assert_not_called()
