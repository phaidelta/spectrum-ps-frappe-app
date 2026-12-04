from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.chat import members


def raven_user(name, type="User", full_name=None, enabled=1):
	return frappe._dict(name=name, type=type, full_name=full_name or name, user_image=None, enabled=enabled)


BOT_CUSTOMER = raven_user("CUST-BOT", "Bot", "CUST-BOT")
BOT_REALTOR = raven_user("RLT-00001", "Bot", "RLT-00001")
TECH = raven_user("tech@x.com", full_name="Tina Tech")
ADMIN = raven_user("admin@x.com", full_name="Adam Admin")


class TestTicketChatMembers(IntegrationTestCase):
	def _patch_common(self, can_manage=True):
		return (
			patch.object(members, "_ticket_for_channel", return_value="SO-1"),
			patch.object(members.frappe, "has_permission", return_value=True),
			patch.object(members, "can_manage_members", return_value=can_manage),
		)

	def test_members_are_labelled_and_parties_are_not_removable(self):
		a, b, c = self._patch_common()
		rows = [
			frappe._dict(name=f"M{i}", user_id=user.name, is_admin=0)
			for i, user in enumerate([TECH, ADMIN, BOT_CUSTOMER, BOT_REALTOR])
		]
		with (
			a,
			b,
			c,
			patch.object(members.frappe, "get_all", return_value=rows),
			patch.object(members, "_raven_users", return_value=[TECH, ADMIN, BOT_CUSTOMER, BOT_REALTOR]),
			patch.object(
				members,
				"_bot_parties",
				return_value={
					"CUST-BOT": ("Customer", "CUST-1", "Ann Lee"),
					"RLT-00001": ("Realtor", "RLT-00001", "Jane Doe"),
				},
			),
			patch.object(
				members,
				"_user_roles",
				return_value={
					"tech@x.com": members.ROLE_TECHNICIAN,
					"admin@x.com": members.ROLE_ADMINISTRATOR,
				},
			),
		):
			result = members.get_members("CH-1")

		by_id = {m["user_id"]: m for m in result["members"]}
		self.assertEqual(
			[m["role"] for m in result["members"]], ["Customer", "Realtor", "Technician", "Administrator"]
		)
		self.assertEqual(by_id["RLT-00001"]["full_name"], "Jane Doe")
		self.assertEqual(by_id["CUST-BOT"]["party_name"], "CUST-1")
		self.assertFalse(by_id["CUST-BOT"]["removable"])
		self.assertFalse(by_id["RLT-00001"]["removable"])
		self.assertTrue(by_id["tech@x.com"]["removable"])

	def test_nobody_is_removable_without_manage_role(self):
		a, b, c = self._patch_common(can_manage=False)
		with (
			a,
			b,
			c,
			patch.object(
				members.frappe, "get_all", return_value=[frappe._dict(user_id="tech@x.com", is_admin=0)]
			),
			patch.object(members, "_raven_users", return_value=[TECH]),
			patch.object(members, "_user_roles", return_value={"tech@x.com": members.ROLE_TECHNICIAN}),
		):
			result = members.get_members("CH-1")
		self.assertFalse(result["can_manage"])
		self.assertFalse(result["members"][0]["removable"])

	def test_changes_need_manage_role(self):
		a, b, c = self._patch_common(can_manage=False)
		with a, b, c, self.assertRaises(frappe.PermissionError):
			members.remove_member("CH-1", "tech@x.com")
		with a, b, c, self.assertRaises(frappe.PermissionError):
			members.add_members("CH-1", ["tech@x.com"])

	def test_customer_and_realtor_bots_cannot_be_removed_or_added(self):
		a, b, c = self._patch_common()
		with a, b, c, patch.object(members.frappe.db, "get_value", return_value="Bot"):
			with self.assertRaises(frappe.ValidationError):
				members.remove_member("CH-1", "RLT-00001")
		with (
			a,
			b,
			c,
			patch.object(members, "_workspace_members", return_value={"RLT-00001"}),
			patch.object(members, "_raven_users", return_value=[BOT_REALTOR]),
			patch.object(members.frappe, "get_all", return_value=[]),
			self.assertRaises(frappe.ValidationError),
		):
			members.add_members("CH-1", ["RLT-00001"])

	def test_only_workspace_members_can_be_added(self):
		a, b, c = self._patch_common()
		with (
			a,
			b,
			c,
			patch.object(members, "_workspace_members", return_value=set()),
			patch.object(members, "_raven_users", return_value=[TECH]),
			patch.object(members.frappe, "get_all", return_value=[]),
			self.assertRaises(frappe.ValidationError),
		):
			members.add_members("CH-1", ["tech@x.com"])

	def test_existing_members_are_skipped(self):
		a, b, c = self._patch_common()
		with (
			a,
			b,
			c,
			patch.object(members, "_workspace_members", return_value={"tech@x.com"}),
			patch.object(members, "_raven_users", return_value=[TECH]),
			patch.object(members.frappe, "get_all", return_value=["tech@x.com"]),
			patch.object(members, "_after_members_added") as after,
		):
			result = members.add_members("CH-1", ["tech@x.com"])
		self.assertEqual(result["added"], [])
		after.assert_not_called()

	def test_user_roles(self):
		def get_all(doctype, filters=None, **kwargs):
			if doctype == "Has Role":
				return ["tech@x.com"] if filters["role"] == "Technician" else ["admin@x.com"]
			if doctype == "Technician":
				# staff@x.com keeps a Technician record but lost the role: not a technician
				return ["tech@x.com", "staff@x.com"]
			raise AssertionError(doctype)

		with patch.object(members.frappe, "get_all", side_effect=get_all):
			roles = members._user_roles(["tech@x.com", "admin@x.com", "staff@x.com"])
		self.assertEqual(
			roles,
			{
				"tech@x.com": members.ROLE_TECHNICIAN,
				"admin@x.com": members.ROLE_ADMINISTRATOR,
				"staff@x.com": members.ROLE_STAFF,
			},
		)
