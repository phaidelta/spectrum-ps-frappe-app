# Copyright (c) 2026, phAIdelta and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.context_managers import as_user
from spectrum_ps.utils import normalize_phone


class Realtor(Document):
	"""A realtor linked to Sales Orders (`Sales Order.custom_other_linked_customers`).

	Unique by `mobile_no`. A realtor can use several emails (`email_ids`); `email_id` is the default, and
	each Sales Order row keeps the email given for that order. Like a Customer, a realtor talks in
	ticket channels through their own Raven Bot and has an active Sales Order for WhatsApp replies.
	"""

	def validate(self):
		self.realtor_name = (self.realtor_name or "").strip()
		self.mobile_no = self._normalized_mobile_no()
		self._sync_emails()

	def _normalized_mobile_no(self) -> str:
		try:
			return normalize_phone(self.mobile_no)
		except ValueError as e:
			frappe.throw(_("Mobile No is invalid: {0}").format(str(e)))

	def _sync_emails(self):
		"""De-duplicate `email_ids` (ignoring case) and keep the default `email_id` in that list."""
		seen = set()
		for row in list(self.email_ids):
			row.email_id = (row.email_id or "").strip()
			key = row.email_id.lower()
			if not key or key in seen:
				self.remove(row)
				continue
			seen.add(key)

		self.email_id = (self.email_id or "").strip()
		if self.email_id and self.email_id.lower() not in seen:
			self.append("email_ids", {"email_id": self.email_id})
		elif not self.email_id and self.email_ids:
			self.email_id = self.email_ids[0].email_id

	def has_email(self, email: str) -> bool:
		email = (email or "").strip().lower()
		return bool(email) and any((row.email_id or "").lower() == email for row in self.email_ids)

	def add_email(self, email: str | None) -> bool:
		"""Remember another email for this realtor. Returns True when it was new (the caller saves)."""
		email = (email or "").strip()
		if not email or self.has_email(email):
			return False

		self.append("email_ids", {"email_id": email})
		if not self.email_id:
			self.email_id = email
		return True

	def after_insert(self):
		self.ensure_raven_bot()

	def on_update(self):
		before = self.get_doc_before_save()
		if before and before.realtor_name != self.realtor_name and self.raven_bot:
			sync_realtor_raven_user(frappe._dict(name=self.raven_bot))

	def on_trash(self):
		remove_realtor_bot(self)

	def ensure_raven_bot(self) -> str:
		"""Make sure this realtor has a Raven Bot (named after the Realtor ID) and that it is linked."""
		bot_id = self.name

		with as_user(SYSTEM_MANAGER_USER):
			if not frappe.db.exists("Raven Bot", bot_id):
				frappe.log(f"Creating Raven Bot `{bot_id}` for Realtor `{self.name}`")
				raven_bot = frappe.new_doc("Raven Bot")
				raven_bot.bot_name = bot_id
				raven_bot.insert(ignore_permissions=True)

			if self.raven_bot != bot_id:
				frappe.log(f"Linking Raven Bot `{bot_id}` to Realtor `{self.name}`")
				self.db_set("raven_bot", bot_id)

			sync_realtor_raven_user(frappe._dict(name=bot_id))

		return bot_id


def sync_realtor_raven_user(doc, method=None):
	"""Raven Bot.on_update: keep a realtor's Raven User name in line with `realtor_name`.

	The bot itself keeps its neutral name (the Realtor ID); the "(Realtor)" label belongs in the UI.
	"""
	with as_user(SYSTEM_MANAGER_USER):
		realtor_name = frappe.db.get_value("Realtor", {"raven_bot": doc.name}, "realtor_name")
		if not realtor_name:
			return  # Not a realtor's bot (or not linked yet)

		raven_user_name = frappe.db.get_value("Raven Bot", doc.name, "raven_user")
		if not raven_user_name:
			frappe.throw(_("Raven Bot {0} must have a linked Raven User.").format(doc.name))

		first_name = realtor_name.split()[0] if realtor_name.split() else realtor_name
		raven_user = frappe.get_doc("Raven User", raven_user_name)
		if raven_user.full_name == realtor_name and raven_user.first_name == first_name:
			return

		raven_user.full_name = realtor_name
		raven_user.first_name = first_name
		raven_user.save(ignore_permissions=True)
		frappe.log(f"Updated Raven User `{raven_user.name}` for Realtor `{realtor_name}`")


def remove_realtor_bot(doc):
	"""Realtor deleted: unlink and delete their Raven Bot.

	The link is cleared before the bot is deleted, otherwise Frappe refuses to delete a Raven Bot that
	the Realtor still links to.
	"""
	bot_id = doc.raven_bot
	if not bot_id:
		return

	doc.db_set("raven_bot", None)
	with as_user(SYSTEM_MANAGER_USER):
		if frappe.db.exists("Raven Bot", bot_id):
			frappe.log(f"Removing Raven Bot `{bot_id}` for deleted Realtor `{doc.name}`")
			frappe.delete_doc("Raven Bot", bot_id, ignore_permissions=True)
