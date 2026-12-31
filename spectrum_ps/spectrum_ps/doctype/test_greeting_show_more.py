from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import customer_bot


class TestGreetingShowMore(IntegrationTestCase):
	def _party(self, doctype="Customer", name="CUST-1"):
		return frappe._dict(doctype=doctype, name=name)

	def _order(self, name, item_name):
		return SimpleNamespace(
			name=name,
			customer_address=None,
			items=[frappe._dict(item_name=item_name)],
		)

	def test_customer_show_more_returns_first_greeting_sales_order(self):
		customer = self._party()
		order_1 = self._order("TKT-202610-035", "Plumbing")
		order_2 = self._order("TKT-202610-036", "Electrical")

		with (
			patch.object(
				frappe.db,
				"get_value",
				return_value="TKT-202610-035",
			),
			patch.object(frappe, "get_doc", side_effect=lambda doctype, name: order_1),
			patch.object(customer_bot, "get_customer_recent_so") as recent,
		):
			response = customer_bot.handle_incoming_message(
				{
					"ButtonPayload": "btn_order_greet_show_more",
					"OriginalRepliedMessageSid": "SM001",
				},
				customer,
			)

		self.assertIn("TKT-202610-035", response)
		self.assertNotIn("TKT-202610-036", response)
		recent.assert_not_called()

	def test_second_greeting_returns_second_sales_order(self):
		customer = self._party()
		order_2 = self._order("TKT-202610-036", "Electrical")

		with (
			patch.object(frappe.db, "get_value", return_value="TKT-202610-036"),
			patch.object(frappe, "get_doc", return_value=order_2),
		):
			response = customer_bot.handle_incoming_message(
				{
					"ButtonPayload": "btn_order_greet_show_more",
					"OriginalRepliedMessageSid": "SM002",
				},
				customer,
			)

		self.assertIn("TKT-202610-036", response)

	def test_realtor_show_more_resolves_original_sid(self):
		realtor = self._party("Realtor", "RLT-1")
		order = self._order("TKT-202610-035", "Plumbing")

		with (
			patch.object(frappe.db, "get_value", return_value="TKT-202610-035") as lookup,
			patch.object(frappe, "get_doc", return_value=order),
		):
			response = customer_bot.handle_incoming_message(
				{
					"ButtonPayload": "btn_realtor_greet_show_more",
					"OriginalRepliedMessageSid": "SM001",
				},
				realtor,
			)

		self.assertIn("TKT-202610-035", response)
		lookup.assert_called_once_with(
			"Customer Message Outbound Queue",
			{
				"message_sid": "SM001",
				"recipient_type": "Realtor",
				"recipient": "RLT-1",
			},
			"sales_order",
		)

	def test_missing_original_sid_returns_support_message(self):
		customer = self._party()

		with (
			patch.object(frappe.db, "get_value") as lookup,
			patch.object(customer_bot, "get_customer_recent_so") as recent,
		):
			response = customer_bot.handle_incoming_message(
				{"ButtonPayload": "btn_order_greet_show_more"},
				customer,
			)

		self.assertIn("contact support", response)
		lookup.assert_not_called()
		recent.assert_not_called()

	def test_unknown_sid_returns_support_message(self):
		customer = self._party()

		with patch.object(frappe.db, "get_value", return_value=None):
			response = customer_bot.handle_incoming_message(
				{
					"ButtonPayload": "btn_order_greet_show_more",
					"OriginalRepliedMessageSid": "SM-UNKNOWN",
				},
				customer,
			)

		self.assertIn("contact support", response)

	def test_wrong_recipient_does_not_return_other_sales_order(self):
		customer = self._party("Customer", "CUST-1")

		with (
			patch.object(frappe.db, "get_value", return_value=None) as lookup,
			patch.object(frappe, "get_doc") as get_doc,
		):
			response = customer_bot.handle_incoming_message(
				{
					"ButtonPayload": "btn_order_greet_show_more",
					"OriginalRepliedMessageSid": "SM-OTHER-CUSTOMER",
				},
				customer,
			)

		self.assertIn("contact support", response)
		lookup.assert_called_once()
		get_doc.assert_not_called()

	def test_matching_record_without_sales_order_returns_support_message(self):
		customer = self._party()

		with patch.object(frappe.db, "get_value", return_value=None):
			response = customer_bot.handle_incoming_message(
				{
					"ButtonPayload": "btn_realtor_greet_show_more",
					"OriginalRepliedMessageSid": "SM-NO-SALES-ORDER",
				},
				customer,
			)

		self.assertIn("contact support", response)

	def test_deleted_sales_order_returns_support_message(self):
		customer = self._party()

		with (
			patch.object(frappe.db, "get_value", return_value="TKT-DELETED"),
			patch.object(frappe, "get_doc", side_effect=frappe.DoesNotExistError),
		):
			response = customer_bot.handle_incoming_message(
				{
					"ButtonPayload": "btn_order_greet_show_more",
					"OriginalRepliedMessageSid": "SM-DELETED",
				},
				customer,
			)

		self.assertIn("contact support", response)

	def test_unrelated_button_behavior_is_preserved(self):
		customer = self._party()

		response = customer_bot.handle_incoming_message(
			{"ButtonPayload": "btn_order_technician_assigned_continue"},
			customer,
		)

		self.assertEqual(response, "")
