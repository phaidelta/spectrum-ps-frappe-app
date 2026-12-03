import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import customer_bot


def _order(**fields):
	# Not a frappe._dict: its `items` would be dict.items
	defaults = dict(
		name="TKT-2026.12.-001",
		customer_address=None,
		custom_ticket_status="New",
		transaction_date="2026-12-03",
		custom_notes=None,
		_assign=None,
		items=[frappe._dict(item_name="Plumbing"), frappe._dict(item_name="Electrical")],
	)
	return SimpleNamespace(**{**defaults, **fields})


class TestTicketDetailsMessage(IntegrationTestCase):
	def test_show_more_lists_ticket_details(self):
		address = frappe._dict(
			address_line1="12 Main St",
			address_line2="Apt 4",
			city="Springfield",
			state="IL",
			pincode="62701",
			country="United States",
		)
		with patch.object(customer_bot, "get_cached_doc_or_none", return_value=address):
			message = customer_bot.get_ticket_details_message(
				_order(customer_address="ADDR-1", custom_notes="Leaking tap in kitchen")
			)

		self.assertIn("TKT-2026.12.-001", message)
		self.assertIn("Status: Received", message)
		self.assertIn("Plumbing / Electrical", message)
		self.assertIn("12 Main St, Apt 4, Springfield, IL, 62701, United States", message)
		self.assertIn("Notes: Leaking tap in kitchen", message)
		self.assertNotIn("Technician:", message)

	def test_technician_is_hidden_until_accepted(self):
		assign = json.dumps(["tech@example.com"])
		with patch.object(customer_bot, "get_fullname", return_value="Tom Tech"):
			assigned = customer_bot.get_ticket_details_message(
				_order(custom_ticket_status="Assigned", _assign=assign)
			)
			accepted = customer_bot.get_ticket_details_message(
				_order(custom_ticket_status="Accepted", _assign=assign)
			)

		self.assertNotIn("Tom Tech", assigned)
		self.assertIn("Status: Technician assigned", accepted)
		self.assertIn("Technician: Tom Tech", accepted)

	def test_long_notes_are_cut(self):
		message = customer_bot.get_ticket_details_message(_order(custom_notes="x" * 1000))
		notes_line = next(line for line in message.splitlines() if line.startswith("Notes: "))
		self.assertLessEqual(len(notes_line), len("Notes: ") + customer_bot.MAX_NOTES_LENGTH)

	def test_missing_fields_fall_back_to_dash(self):
		message = customer_bot.get_ticket_details_message(
			SimpleNamespace(customer_address=None, items=[frappe._dict(item_name="Plumbing")])
		)
		self.assertIn("Plumbing", message)
		self.assertIn("Location: -", message)
