from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.chat import auto_members


def user(name, full_name=None, enabled=1):
	return frappe._dict(name=name, full_name=full_name or name, enabled=enabled)


USERS = {
	"admin@x.com": user("admin@x.com", "Adam Admin"),
	"sysman@x.com": user("sysman@x.com", "Sara Sysman"),
	"techadmin@x.com": user("techadmin@x.com", "Tom Techadmin"),
	"techmanual@x.com": user("techmanual@x.com", "Tia Techmanual"),
	"staff@x.com": user("staff@x.com", "Stan Staff"),
	"gone@x.com": user("gone@x.com", "Gina Gone", enabled=0),
	"noraven@x.com": user("noraven@x.com", "Ned Noraven"),
}

ROLE_HOLDERS = {
	"Administrator": ["Administrator"],
	"admin@x.com": ["Administrator"],
	"sysman@x.com": ["System Manager"],
	"techadmin@x.com": ["System Manager"],
	"techmanual@x.com": ["System Manager"],
	"gone@x.com": ["System Manager"],
}


class TestTicketChatAutoAdd(IntegrationTestCase):
	def _candidates(self, add_all_administrators, manual):
		with (
			patch.object(auto_members, "_users_with_roles", return_value=ROLE_HOLDERS),
			patch.object(
				auto_members, "_technician_user_ids", return_value={"techadmin@x.com", "techmanual@x.com"}
			),
			patch.object(
				auto_members,
				"_user_details",
				side_effect=lambda ids: {
					i: USERS.get(i, user(i, "Administrator" if i == "Administrator" else i)) for i in ids
				},
			),
			patch.object(
				auto_members,
				"_raven_user_ids",
				side_effect=lambda ids: {i for i in ids if i != "noraven@x.com"},
			),
		):
			return auto_members.get_auto_add_candidates(add_all_administrators, manual)

	def test_role_rule_leaves_out_technicians(self):
		result = self._candidates(True, [])
		added = {u["user_id"] for u in result["users"] if not u["skipped"]}
		self.assertEqual(added, {"Administrator", "admin@x.com", "sysman@x.com"})
		self.assertEqual({u["user_id"] for u in result["excluded"]}, {"techadmin@x.com", "techmanual@x.com"})
		self.assertTrue(all(u["excluded"] == auto_members.EXCLUDED_TECHNICIAN for u in result["excluded"]))

	def test_manual_users_are_added_even_if_technician(self):
		result = self._candidates(True, [{"user": "techmanual@x.com"}, {"user": "staff@x.com"}])
		by_id = {u["user_id"]: u for u in result["users"]}
		self.assertEqual(by_id["techmanual@x.com"]["reasons"], [auto_members.REASON_MANUAL])
		self.assertIsNone(by_id["techmanual@x.com"]["skipped"])
		self.assertEqual(by_id["staff@x.com"]["reasons"], [auto_members.REASON_MANUAL])
		self.assertNotIn("techmanual@x.com", {u["user_id"] for u in result["excluded"]})

	def test_manual_and_role_reasons_are_merged(self):
		result = self._candidates(True, ["admin@x.com", "admin@x.com"])
		admin = next(u for u in result["users"] if u["user_id"] == "admin@x.com")
		self.assertEqual(admin["reasons"], [auto_members.REASON_MANUAL, auto_members.REASON_ROLE])
		self.assertEqual(admin["roles"], ["Administrator"])

	def test_toggle_off_only_adds_manual_users(self):
		result = self._candidates(False, ["staff@x.com"])
		self.assertEqual([u["user_id"] for u in result["users"]], ["staff@x.com"])
		self.assertEqual(result["excluded"], [])

	def test_disabled_and_non_raven_users_are_skipped(self):
		result = self._candidates(True, ["noraven@x.com"])
		by_id = {u["user_id"]: u for u in result["users"]}
		self.assertEqual(by_id["gone@x.com"]["skipped"], auto_members.SKIPPED_DISABLED)
		self.assertEqual(by_id["noraven@x.com"]["skipped"], auto_members.SKIPPED_NO_RAVEN_USER)
		# Skipped users are listed after the ones who are added
		skipped_flags = [u["skipped"] is not None for u in result["users"]]
		self.assertEqual(skipped_flags, sorted(skipped_flags))

	def test_manual_users_accept_json(self):
		self.assertEqual(
			auto_members._parse_manual_users('["a@x.com", "b@x.com", "a@x.com"]'), ["a@x.com", "b@x.com"]
		)
		self.assertEqual(auto_members._parse_manual_users(""), [])

	def test_preview_uses_given_values_or_saved_settings(self):
		with (
			patch.object(auto_members.frappe, "has_permission", return_value=True),
			patch.object(auto_members, "get_auto_add_candidates", return_value="given") as given,
			patch.object(auto_members, "get_ticket_chat_auto_add_users", return_value="saved"),
		):
			self.assertEqual(auto_members.preview_auto_add_users(), "saved")
			self.assertEqual(auto_members.preview_auto_add_users("1", '["a@x.com"]'), "given")
			given.assert_called_with(True, '["a@x.com"]')
			auto_members.preview_auto_add_users("false", [])
			given.assert_called_with(False, [])

	def test_preview_needs_settings_permission(self):
		with patch.object(auto_members.frappe, "has_permission", side_effect=frappe.PermissionError):
			with self.assertRaises(frappe.PermissionError):
				auto_members.preview_auto_add_users()

	def test_technicians_by_role_only(self):
		def get_all(doctype, filters=None, **kwargs):
			if doctype == "Has Role":
				self.assertEqual(filters["role"], "Technician")
				return ["role@x.com"]
			if doctype == "Technician":
				return ["role@x.com", "record@x.com"]
			raise AssertionError(doctype)

		with patch.object(auto_members.frappe, "get_all", side_effect=get_all):
			# record@x.com only has a Technician record (role taken away): not a technician
			self.assertEqual(
				auto_members._technician_user_ids(["role@x.com", "record@x.com", "other@x.com"]),
				{"role@x.com"},
			)
