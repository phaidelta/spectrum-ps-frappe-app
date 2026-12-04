from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.chat import sender_roles

BOTH = "both@x.com"
TECH = "tech@x.com"
ADMIN = "admin@x.com"
STAFF = "staff@x.com"


def fake_get_all(technicians, administrators, assignees):
	"""frappe.get_all for Technician, Has Role and ToDo, recording the ToDo queries."""
	calls = []

	def get_all(doctype, filters=None, pluck=None, **kwargs):
		calls.append(doctype)
		if doctype == "Technician":
			return [user for user in technicians if user in filters["user"][1]]
		if doctype == "Has Role":
			return [user for user in administrators if user in filters["parent"][1]]
		if doctype == "ToDo":
			return list(assignees)
		raise AssertionError(doctype)

	return get_all, calls


class TestChatSenderRoles(IntegrationTestCase):
	def roles(self, users, ticket, assignees=()):
		get_all, calls = fake_get_all([BOTH, TECH], [BOTH, ADMIN], assignees)
		with patch.object(sender_roles.frappe, "get_all", side_effect=get_all):
			return sender_roles.staff_roles(users, ticket), calls

	def test_single_roles(self):
		roles, calls = self.roles([TECH, ADMIN, STAFF], "SO-1")
		self.assertEqual(
			roles,
			{
				TECH: sender_roles.ROLE_TECHNICIAN,
				ADMIN: sender_roles.ROLE_ADMINISTRATOR,
				STAFF: sender_roles.ROLE_STAFF,
			},
		)
		# Nobody is both, so the ticket's assignments are not needed
		self.assertNotIn("ToDo", calls)

	def test_admin_and_technician_is_technician_only_when_assigned(self):
		roles, _ = self.roles([BOTH], "SO-1", assignees=[BOTH])
		self.assertEqual(roles[BOTH], sender_roles.ROLE_TECHNICIAN)

		roles, _ = self.roles([BOTH], "SO-1", assignees=[TECH])
		self.assertEqual(roles[BOTH], sender_roles.ROLE_ADMINISTRATOR)

	def test_admin_and_technician_without_a_ticket_is_administrator(self):
		roles, calls = self.roles([BOTH], None)
		self.assertEqual(roles[BOTH], sender_roles.ROLE_ADMINISTRATOR)
		self.assertNotIn("ToDo", calls)

	def test_cancelled_assignments_do_not_count(self):
		with patch.object(sender_roles.frappe, "get_all", return_value=[]) as get_all:
			sender_roles.ticket_assignees("SO-1")
		self.assertEqual(get_all.call_args.kwargs["filters"]["status"], ["!=", "Cancelled"])

	def test_with_role(self):
		self.assertEqual(sender_roles.with_role(" Sam ", "Technician"), "Sam (Technician)")
		self.assertEqual(sender_roles.with_role("Sam", sender_roles.ROLE_STAFF), "Sam")
		self.assertEqual(sender_roles.with_role("Sam", None), "Sam")

	def test_get_sender_roles_hides_staff(self):
		with (
			patch.object(sender_roles.frappe, "has_permission", return_value=True),
			patch.object(sender_roles, "ticket_for_channel", return_value="SO-1"),
			patch.object(
				sender_roles,
				"staff_roles",
				return_value={BOTH: sender_roles.ROLE_TECHNICIAN, STAFF: sender_roles.ROLE_STAFF},
			) as staff_roles,
		):
			result = sender_roles.get_sender_roles("CH-1", f'["{BOTH}", "{STAFF}"]')
		self.assertEqual(result, {BOTH: "Technician", STAFF: None})
		staff_roles.assert_called_once_with([BOTH, STAFF], "SO-1")
