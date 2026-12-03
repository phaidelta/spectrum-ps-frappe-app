from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import handlers


class FakeDoc(frappe._dict):
	def __init__(self, changed=(), in_insert=False, **fields):
		super().__init__(**fields)
		self.flags = frappe._dict(in_insert=in_insert)
		self._changed = set(changed)

	def has_value_changed(self, field):
		return field in self._changed


def published(publish):
	"""`{user: (event, payload)}` from mocked frappe.publish_realtime calls."""
	return {c.kwargs["user"]: (c.args[0], c.args[1]) for c in publish.call_args_list}


class TestRealtimeHandlers(IntegrationTestCase):
	def _patch_audience(self, managers=("admin@x.com",), channel=("tech@x.com",), assignees=("tech@x.com",)):
		return (
			patch.object(handlers, "_system_managers", return_value=set(managers)),
			patch.object(handlers, "_channel_users", return_value=set(channel)),
			patch.object(handlers, "_assignees", return_value=set(assignees)),
		)

	def test_ticket_update_goes_to_staff_channel_and_assignees(self):
		ticket = frappe._dict(
			name="TKT-1",
			custom_ticket_status="Accepted",
			docstatus=1,
			modified="2026-12-03 10:00:00",
			custom_raven_channel="CH-1",
			customer="CUST-1",
		)
		a, b, c = self._patch_audience()
		with (
			a,
			b,
			c,
			patch.object(handlers.frappe.db, "get_value", return_value=ticket),
			patch.object(handlers.frappe, "publish_realtime") as publish,
		):
			handlers.on_sales_order_change(FakeDoc(name="TKT-1"), "on_update_after_submit")

		sent = published(publish)
		self.assertEqual(set(sent), {"admin@x.com", "tech@x.com"})
		event, payload = sent["tech@x.com"]
		self.assertEqual(event, handlers.TICKET_UPDATED_EVENT)
		self.assertEqual(payload["ticket_id"], "TKT-1")
		self.assertEqual(payload["status"], "Accepted")
		self.assertEqual(payload["assigned_to"], ["tech@x.com"])
		self.assertTrue(all(c.kwargs["after_commit"] for c in publish.call_args_list))

	def test_on_update_during_insert_is_skipped(self):
		with patch.object(handlers, "publish_ticket_updated") as publish:
			handlers.on_sales_order_change(FakeDoc(name="TKT-1", in_insert=True), "on_update")
		self.assertFalse(publish.called)

	def test_unassigned_technician_is_told(self):
		doc = FakeDoc(reference_type="Sales Order", reference_name="TKT-1", allocated_to="old@x.com")
		with patch.object(handlers, "publish_ticket_updated") as publish:
			handlers.on_todo_change(doc, "on_trash")
		self.assertEqual(publish.call_args.kwargs["extra_users"], {"old@x.com"})

	def test_todo_saves_without_status_change_are_ignored(self):
		doc = FakeDoc(reference_type="Sales Order", reference_name="TKT-1", allocated_to="t@x.com")
		with patch.object(handlers, "publish_ticket_updated") as publish:
			handlers.on_todo_change(doc, "on_update")
		self.assertFalse(publish.called)

	def test_chat_message_carries_the_message(self):
		doc = FakeDoc(
			name="MSG-1",
			channel_id="CH-1",
			owner="tech@x.com",
			message_type="Text",
			text="<p>Hi</p>",
			creation="2026-12-03 10:00:00",
			modified="2026-12-03 10:00:00",
		)
		with (
			patch.object(handlers, "_ticket_for_channel", return_value="TKT-1"),
			patch.object(handlers, "_channel_users", return_value={"tech@x.com"}),
			patch.object(handlers, "_system_managers", return_value={"admin@x.com"}),
			patch.object(handlers.frappe, "publish_realtime") as publish,
		):
			handlers.on_raven_message_insert(doc)

		event, payload = published(publish)["admin@x.com"]
		self.assertEqual(event, handlers.CHAT_MESSAGE_EVENT)
		self.assertEqual(payload["event"], "created")
		self.assertEqual(payload["message_details"]["text"], "<p>Hi</p>")
		self.assertEqual(payload["message_details"]["channel_id"], "CH-1")

	def test_messages_outside_ticket_channels_are_not_published(self):
		doc = FakeDoc(name="MSG-1", channel_id="DM-1", owner="a@x.com")
		with (
			patch.object(handlers, "_ticket_for_channel", return_value=None),
			patch.object(handlers.frappe, "publish_realtime") as publish,
		):
			handlers.on_raven_message_insert(doc)
		self.assertFalse(publish.called)

	def test_membership_goes_only_to_that_user_and_skips_bots(self):
		doc = FakeDoc(name="M-1", channel_id="CH-1", user_id="tech@x.com")
		with (
			patch.object(handlers.frappe.db, "exists", return_value=True),
			patch.object(handlers, "_ticket_for_channel", return_value="TKT-1"),
			patch.object(handlers.frappe, "publish_realtime") as publish,
		):
			handlers.on_channel_member_insert(doc)
		self.assertEqual(set(published(publish)), {"tech@x.com"})

		with (
			patch.object(handlers.frappe.db, "exists", return_value=False),
			patch.object(handlers.frappe, "publish_realtime") as publish,
		):
			handlers.on_channel_member_insert(FakeDoc(name="M-2", channel_id="CH-1", user_id="CUST-BOT"))
		self.assertFalse(publish.called)
