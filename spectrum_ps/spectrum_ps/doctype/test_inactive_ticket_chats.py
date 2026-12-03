from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import messaging
from spectrum_ps.config.logic_config import CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES
from spectrum_ps.spectrum_ps.doc_events import raven_message


def staff_text(text="Hello"):
	return frappe._dict(
		name="MSG-1", channel_id="CH-1", message_type="Text", text=text, owner="agent@example.com"
	)


class TestInactiveTicketChats(IntegrationTestCase):
	def test_paid_and_cancelled_tickets_are_inactive(self):
		self.assertIn("Paid", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES)
		self.assertIn("Cancelled", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES)
		filters = messaging._active_sales_order_filters()
		self.assertEqual(filters["custom_ticket_status"][1], CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES)

	def test_inactive_lookup(self):
		cases = [
			(frappe._dict(name="TKT-1", custom_ticket_status="Paid", docstatus=1), True),
			(frappe._dict(name="TKT-1", custom_ticket_status="In Progress", docstatus=2), True),
			(frappe._dict(name="TKT-1", custom_ticket_status="In Progress", docstatus=1), False),
			(None, False),
		]
		for order, inactive in cases:
			with patch.object(messaging.frappe.db, "get_value", return_value=order):
				result = messaging.get_inactive_sales_order_by_raven_channel("CH-1")
			self.assertEqual(bool(result), inactive)

	def test_message_in_paid_ticket_posts_a_note_and_is_not_forwarded(self):
		paid = frappe._dict(name="TKT-1", custom_ticket_status="Paid", docstatus=1)
		with (
			patch.object(raven_message, "_get_sales_order_and_recipients", return_value=(None, None, [])),
			patch.object(raven_message, "get_inactive_sales_order_by_raven_channel", return_value=paid),
			patch.object(raven_message, "post_ticket_system_message") as note,
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			raven_message.send_outbound_whatsapp(staff_text())

		self.assertFalse(enqueue.called)
		self.assertEqual(note.call_args.args[0], "TKT-1")
		self.assertIn("inactive channel", note.call_args.args[1])
		self.assertIn("Paid", note.call_args.args[1])

	def test_message_outside_ticket_channels_posts_nothing(self):
		with (
			patch.object(raven_message, "_get_sales_order_and_recipients", return_value=(None, None, [])),
			patch.object(raven_message, "get_inactive_sales_order_by_raven_channel", return_value=None),
			patch.object(raven_message, "post_ticket_system_message") as note,
		):
			raven_message.send_outbound_whatsapp(staff_text())

		self.assertFalse(note.called)
