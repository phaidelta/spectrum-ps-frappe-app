import json
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import messaging
from spectrum_ps.config.logic_config import (
	CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES,
	INACTIVE_TICKET_STATUSES,
)
from spectrum_ps.spectrum_ps.doc_events import raven_message, sales_order


def staff_text(text="Hello"):
	return frappe._dict(
		name="MSG-1", channel_id="CH-1", message_type="Text", text=text, owner="agent@example.com"
	)


class TestInactiveTicketChats(IntegrationTestCase):
	def test_closed_and_cancelled_tickets_are_inactive_but_paid_is_not(self):
		self.assertIn("Closed", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES)
		self.assertIn("Cancelled", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES)
		self.assertNotIn("Paid", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES)
		self.assertNotIn("Paid", INACTIVE_TICKET_STATUSES)
		filters = messaging._active_sales_order_filters()
		self.assertEqual(filters["custom_ticket_status"][1], CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES)

	def test_inactive_lookup(self):
		cases = [
			(frappe._dict(name="TKT-1", custom_ticket_status="Closed", docstatus=1), True),
			(frappe._dict(name="TKT-1", custom_ticket_status="In Progress", docstatus=2), True),
			(frappe._dict(name="TKT-1", custom_ticket_status="In Progress", docstatus=1), False),
			(None, False),
		]
		for order, inactive in cases:
			with patch.object(messaging.frappe.db, "get_value", return_value=order):
				result = messaging.get_inactive_sales_order_by_raven_channel("CH-1")
			self.assertEqual(bool(result), inactive)

	def test_message_in_closed_ticket_posts_a_note_and_is_not_forwarded(self):
		closed = frappe._dict(name="TKT-1", custom_ticket_status="Closed", docstatus=1)
		with (
			patch.object(raven_message, "_get_sales_order_and_recipients", return_value=(None, None, [])),
			patch.object(raven_message, "get_inactive_sales_order_by_raven_channel", return_value=closed),
			patch.object(raven_message, "post_ticket_system_message") as note,
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			raven_message.send_outbound_whatsapp(staff_text())

		self.assertFalse(enqueue.called)
		self.assertEqual(note.call_args.args[0], "TKT-1")
		self.assertIn("inactive channel", note.call_args.args[1])
		self.assertIn("Closed", note.call_args.args[1])

	def test_message_outside_ticket_channels_posts_nothing(self):
		with (
			patch.object(raven_message, "_get_sales_order_and_recipients", return_value=(None, None, [])),
			patch.object(raven_message, "get_inactive_sales_order_by_raven_channel", return_value=None),
			patch.object(raven_message, "post_ticket_system_message") as note,
		):
			raven_message.send_outbound_whatsapp(staff_text())

		self.assertFalse(note.called)

	def test_closing_a_paid_ticket_notes_the_inactive_channel(self):
		before = frappe._dict(custom_ticket_status="Paid")
		doc = frappe._dict(name="TKT-1", custom_ticket_status="Closed", docstatus=1)
		doc.get_doc_before_save = lambda: before
		with (
			patch.object(sales_order, "post_ticket_system_message") as note,
			patch.object(sales_order, "remove_technicians_on_complete") as remove,
		):
			sales_order.update_sales_order(doc, "on_update_after_submit")

		remove.assert_called_once()
		self.assertEqual(note.call_args.args[0], "TKT-1")
		self.assertEqual(note.call_args.kwargs["event"], "ticket_closed")

	def test_close_is_only_allowed_from_paid(self):
		path = Path(frappe.get_app_path("spectrum_ps")) / "fixtures" / "workflow.json"
		workflow = json.loads(path.read_text())[0]
		into_closed = [t for t in workflow["transitions"] if t["next_state"] == "Closed"]
		self.assertEqual([(t["state"], t["action"]) for t in into_closed], [("Paid", "Close")])
		self.assertIn("Closed", [s["state"] for s in workflow["states"]])
