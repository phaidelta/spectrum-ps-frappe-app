from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doc_events import sales_order, todo

USER = "tech@example.com"
CHANNEL = "CHANNEL-0001"


def fake_exists(*, system_manager: bool, member: bool = True):
	def exists(doctype, filters=None, *args, **kwargs):
		if doctype == "Has Role":
			return system_manager
		if doctype == "Raven Channel Member":
			return member
		return True

	return exists


def fake_get_all(*, technician: bool = True, record: bool = True):
	"""The ticket's assignment (USER), whether USER has the Technician role, and their record."""

	def get_all(doctype, filters=None, *args, **kwargs):
		if doctype == "ToDo":
			return [frappe._dict(allocated_to=USER)]
		if doctype == "Has Role":
			return [USER] if technician else []
		if doctype == "Technician":
			return [USER] if record else []
		raise AssertionError(doctype)

	return get_all


class TestTicketChatRemoval(IntegrationTestCase):
	def _complete(self, system_manager: bool, technician: bool = True, record: bool = True):
		doc = frappe._dict(name="SO-0001", custom_ticket_status="Completed", custom_raven_channel=CHANNEL)
		with (
			patch.object(
				sales_order.frappe.db, "exists", side_effect=fake_exists(system_manager=system_manager)
			),
			patch.object(
				sales_order.frappe, "get_all", side_effect=fake_get_all(technician=technician, record=record)
			),
			patch("raven.api.raven_channel_member.remove_channel_member") as remove,
		):
			sales_order.remove_technicians_on_complete(doc)
		return remove

	def test_completed_removes_technician_from_chat(self):
		self._complete(system_manager=False).assert_called_once_with(user_id=USER, channel_id=CHANNEL)

	def test_completed_keeps_system_manager_who_is_also_technician(self):
		self._complete(system_manager=True).assert_not_called()

	def test_completed_keeps_assignee_whose_technician_role_was_taken_away(self):
		# The Technician record stays for its details, but without the role they are not a technician
		self._complete(system_manager=False, technician=False).assert_not_called()

	def test_completed_removes_technician_without_a_record(self):
		self._complete(system_manager=False, record=False).assert_called_once_with(
			user_id=USER, channel_id=CHANNEL
		)

	def test_unassign_skips_assignee_no_longer_in_chat(self):
		doc = SimpleNamespace(
			reference_type="Sales Order", allocated_to=USER, reference_name="SO-0001", name="TODO-0001"
		)
		ticket = frappe._dict(name="SO-0001", custom_raven_channel=CHANNEL)
		with (
			patch.object(
				todo.frappe.db, "exists", side_effect=fake_exists(system_manager=False, member=False)
			),
			patch.object(todo.frappe, "get_cached_doc", side_effect=[frappe._dict(name=USER), ticket]),
			patch.object(todo.frappe, "call") as raven_call,
		):
			todo.remove_assigned_user(doc)
		raven_call.assert_not_called()
