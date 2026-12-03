from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import raven_bots

BOT_ID = "SPS Test Party Bot (Customer)"


class TestPartyRavenBots(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def _leave_orphan_raven_user(self):
		"""What Raven's own bot delete leaves behind: the bot is gone, its Raven User is not."""
		raven_bots.insert_party_bot(BOT_ID)
		frappe.db.delete("Raven Bot", BOT_ID)
		frappe.db.set_value("Raven User", BOT_ID, "bot", None)
		self.assertTrue(frappe.db.exists("Raven User", BOT_ID))

	def test_new_bot_creates_its_raven_user(self):
		bot = raven_bots.insert_party_bot(BOT_ID)
		self.assertEqual(frappe.db.get_value("Raven Bot", bot.name, "raven_user"), BOT_ID)

	def test_new_bot_reuses_orphan_raven_user(self):
		self._leave_orphan_raven_user()
		frappe.db.set_value("Raven User", BOT_ID, "enabled", 0)

		bot = raven_bots.insert_party_bot(BOT_ID)

		self.assertEqual(frappe.db.get_value("Raven Bot", bot.name, "raven_user"), BOT_ID)
		raven_user = frappe.db.get_value("Raven User", BOT_ID, ["bot", "enabled"], as_dict=True)
		self.assertEqual(raven_user.bot, BOT_ID)
		self.assertEqual(raven_user.enabled, 1)

	def test_raven_user_of_another_bot_is_not_taken_over(self):
		with patch.object(
			raven_bots.frappe.db,
			"get_value",
			return_value=frappe._dict(name=BOT_ID, type="User", bot=None),
		):
			with self.assertRaises(frappe.ValidationError):
				raven_bots.insert_party_bot(BOT_ID)

	def test_delete_removes_bot_and_raven_user(self):
		raven_bots.insert_party_bot(BOT_ID)

		raven_bots.delete_party_bot(BOT_ID)

		self.assertFalse(frappe.db.exists("Raven Bot", BOT_ID))
		self.assertFalse(frappe.db.exists("Raven User", BOT_ID))

	def test_delete_cleans_up_orphan_raven_user(self):
		self._leave_orphan_raven_user()

		raven_bots.delete_party_bot(BOT_ID)

		self.assertFalse(frappe.db.exists("Raven User", BOT_ID))

	def test_linked_raven_user_is_disabled_instead_of_deleted(self):
		self._leave_orphan_raven_user()

		real_delete_doc = frappe.delete_doc

		def delete_doc(doctype, name, **kwargs):
			if doctype == "Raven User":
				raise frappe.LinkExistsError("linked with Raven Message")
			return real_delete_doc(doctype, name, **kwargs)

		with patch.object(raven_bots.frappe, "delete_doc", side_effect=delete_doc):
			raven_bots.delete_bot_raven_user(BOT_ID)

		self.assertEqual(frappe.db.get_value("Raven User", BOT_ID, "enabled"), 0)
