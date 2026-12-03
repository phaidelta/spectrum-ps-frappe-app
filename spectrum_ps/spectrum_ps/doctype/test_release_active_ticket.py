from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doc_events import sales_order


def make_ticket(old_status, new_status):
	before = frappe._dict(custom_ticket_status=old_status)
	doc = frappe._dict(name="TKT-1", custom_ticket_status=new_status, docstatus=1)
	doc.get_doc_before_save = lambda: before
	return doc


class TestReleaseActiveTicket(IntegrationTestCase):
	def test_parties_with_the_ticket_as_active_get_their_next_active_ticket(self):
		holders = {
			("Customer", "custom_active_sales_order"): ["CUST-1"],
			("Realtor", "active_sales_order"): ["RLT-1", "RLT-2"],
		}

		def get_all(doctype, filters, pluck):
			((field, value),) = filters.items()
			self.assertEqual(value, "TKT-1")
			return holders[(doctype, field)]

		with (
			patch.object(sales_order.frappe, "get_all", side_effect=get_all),
			patch.object(
				sales_order.frappe,
				"get_doc",
				side_effect=lambda dt, name: frappe._dict(doctype=dt, name=name),
			),
			patch.object(sales_order, "get_active_sales_order_for_party") as reselect,
		):
			sales_order.release_active_ticket(frappe._dict(name="TKT-1"))

		self.assertEqual(
			[(call.args[0].doctype, call.args[0].name) for call in reselect.call_args_list],
			[("Customer", "CUST-1"), ("Realtor", "RLT-1"), ("Realtor", "RLT-2")],
		)

	def test_moving_to_closed_or_cancelled_releases_the_ticket(self):
		for old, new, released in (
			("Paid", "Closed", True),
			("Assigned", "Cancelled", True),
			("Completed", "Paid", False),
			("Closed", "Closed", False),
		):
			with (
				patch.object(sales_order, "release_active_ticket") as release,
				patch.object(sales_order, "remove_technicians_on_complete"),
				patch.object(sales_order, "handle_closed"),
				patch.object(sales_order, "handle_completed"),
			):
				sales_order.update_sales_order(make_ticket(old, new), "on_update_after_submit")
			self.assertEqual(release.called, released, (old, new))

	def test_cancelling_the_sales_order_releases_the_ticket(self):
		hooks = frappe.get_hooks("doc_events")["Sales Order"]["on_cancel"]
		self.assertIn("spectrum_ps.spectrum_ps.doc_events.sales_order.release_active_ticket", hooks)
