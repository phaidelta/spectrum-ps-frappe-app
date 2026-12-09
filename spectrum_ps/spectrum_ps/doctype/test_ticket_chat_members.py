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


class TestJoinTicketChat(IntegrationTestCase):
	def _patch_read(self, is_member=False, technician=False, can_join=True, blocked=None):
		return (
			patch.object(members, "_ticket_for_channel", return_value="SO-1"),
			patch.object(members.frappe, "has_permission", return_value=True),
			patch.object(members, "_is_member", return_value=is_member),
			patch.object(members, "is_technician", return_value=technician),
			patch.object(members, "can_join_self", return_value=can_join),
			patch.object(members, "_join_blocked_reason", return_value=blocked),
		)

	def test_member_gets_no_reason(self):
		a, b, c, d, e, f = self._patch_read(is_member=True)
		with a, b, c, d, e, f:
			result = members.get_my_membership("CH-1")
		self.assertTrue(result["is_member"])
		self.assertIsNone(result["reason"])
		self.assertFalse(result["can_join"])

	def test_technician_system_manager_is_told_why_and_can_join(self):
		a, b, c, d, e, f = self._patch_read(technician=True)
		with a, b, c, d, e, f:
			result = members.get_my_membership("CH-1")
		self.assertFalse(result["is_member"])
		self.assertEqual(result["reason"], members.NOT_MEMBER_TECHNICIAN)
		self.assertTrue(result["can_join"])

	def test_without_join_role_cannot_join(self):
		a, b, c, d, e, f = self._patch_read(can_join=False)
		with a, b, c, d, e, f:
			result = members.get_my_membership("CH-1")
			self.assertEqual(result["reason"], members.NOT_MEMBER_NOT_ADDED)
			self.assertFalse(result["can_join"])
			with self.assertRaises(frappe.PermissionError):
				members.join_chat("CH-1")

	def test_blocked_join_says_why(self):
		a, b, c, d, e, f = self._patch_read(blocked="Not in workspace")
		with a, b, c, d, e, f:
			result = members.get_my_membership("CH-1")
			self.assertFalse(result["can_join"])
			self.assertEqual(result["join_blocked"], "Not in workspace")
			with self.assertRaises(frappe.PermissionError):
				members.join_chat("CH-1")

	def test_join_adds_only_the_current_user(self):
		a, b, c, d, e, f = self._patch_read()
		with a, b, c, d, e, f, patch.object(members, "_insert_members") as insert:
			result = members.join_chat("CH-1")
		insert.assert_called_once_with("CH-1", [frappe.session.user])
		self.assertEqual(result["added"], [frappe.session.user])

	def test_join_when_already_member_adds_nobody(self):
		a, b, c, d, e, f = self._patch_read(is_member=True)
		with a, b, c, d, e, f, patch.object(members, "_insert_members") as insert:
			result = members.join_chat("CH-1")
		insert.assert_not_called()
		self.assertEqual(result["added"], [])
