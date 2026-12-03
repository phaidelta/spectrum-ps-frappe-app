from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.config.logic_config import SYSTEM_MANAGER_COMPANION_ROLES
from spectrum_ps.spectrum_ps.doc_events import user as user_events

TEST_USER = "test-system-manager-roles@example.com"


class TestSystemManagerCompanionRoles(IntegrationTestCase):
	def test_users_without_system_manager_get_nothing(self):
		self.assertEqual(user_events.get_missing_companion_roles({"Sales User"}), [])

	def test_only_missing_roles_that_exist_are_returned(self):
		with patch.object(user_events.frappe, "get_all", return_value=["Item Manager"]) as get_all:
			missing = user_events.get_missing_companion_roles({"System Manager", "Sales Manager"})

		self.assertEqual(missing, ["Item Manager"])
		asked_for = get_all.call_args.kwargs["filters"]["name"][1]
		self.assertNotIn("Sales Manager", asked_for)

	def test_system_manager_user_gets_companion_roles(self):
		if frappe.db.exists("User", TEST_USER):
			frappe.delete_doc("User", TEST_USER, force=True)

		user = frappe.get_doc(
			{"doctype": "User", "email": TEST_USER, "first_name": "Roles", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		user.add_roles("System Manager")

		roles = set(frappe.get_roles(TEST_USER))
		existing = set(
			frappe.get_all("Role", filters={"name": ["in", SYSTEM_MANAGER_COMPANION_ROLES]}, pluck="name")
		)
		self.assertTrue(existing)
		self.assertLessEqual(existing, roles)
		self.assertIn(
			"Item Price", frappe.get_all("DocPerm", filters={"role": ["in", list(roles)]}, pluck="parent")
		)

		frappe.delete_doc("User", TEST_USER, force=True)
