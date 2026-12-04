from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import customer_bot


class TestGreetingShowMore(IntegrationTestCase):
	def test_customer_and_realtor_show_more_buttons_send_ticket_details(self):
		# Not a frappe._dict: its `items` would be dict.items
		order = SimpleNamespace(customer_address=None, items=[frappe._dict(item_name="Plumbing")])
		realtor = frappe._dict(doctype="Realtor", name="RLT-1")
		for payload in ("btn_order_greet_show_more", "btn_realtor_greet_show_more"):
			with patch.object(customer_bot, "get_customer_recent_so", return_value=order) as recent:
				response = customer_bot.handle_incoming_message({"ButtonPayload": payload}, realtor)

			recent.assert_called_once_with(realtor)
			self.assertIn("Plumbing", response)
