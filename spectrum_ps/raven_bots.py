"""Create and delete the Raven Bots that Customers and Realtors talk through.

Raven names a bot's Raven User after the bot, and does not delete that Raven User when the bot is
deleted: `RavenBot.on_trash` clears `self.raven_user` with `db_set` before calling
`frappe.delete_doc("Raven User", self.raven_user)`, so the delete gets `None` and does nothing. The
Raven User stays behind with `bot` cleared. Inserting a new bot with the same name then fails with
DuplicateEntryError, because `RavenBot.on_update` inserts a fresh Raven User under that name.

These helpers work around that: creating a bot reuses an orphan Raven User of the same name, and
deleting a bot deletes its Raven User too (or disables it when old messages still link to it).
"""

import frappe
from frappe import _

RAVEN_BOT = "Raven Bot"
RAVEN_USER = "Raven User"


def insert_party_bot(bot_id: str):
	"""Insert a Raven Bot named `bot_id`, reusing an orphan Raven User left by a deleted bot."""
	raven_bot = frappe.new_doc(RAVEN_BOT)
	raven_bot.bot_name = bot_id

	orphan = frappe.db.get_value(RAVEN_USER, bot_id, ["name", "type", "bot"], as_dict=True)
	if orphan:
		if orphan.type != "Bot" or (orphan.bot and orphan.bot != bot_id):
			frappe.throw(
				_(
					"Raven User {0} already exists and belongs to someone else, so Raven Bot {0} cannot be created."
				).format(frappe.bold(bot_id))
			)
		# Raven's on_update updates (and re-enables) a linked Raven User instead of inserting one
		frappe.log(f"Reusing orphan Raven User `{bot_id}` for new Raven Bot `{bot_id}`")
		raven_bot.raven_user = orphan.name

	raven_bot.insert(ignore_permissions=True)
	return raven_bot


def delete_party_bot(bot_id: str):
	"""Delete a Raven Bot and its Raven User.

	The caller must clear its own link to the bot first. When the Raven User cannot be deleted because
	messages the bot sent still link to it, it is kept but disabled; `insert_party_bot` reuses it if a
	bot with the same name is created again.
	"""
	if not frappe.db.exists(RAVEN_BOT, bot_id):
		frappe.log(f"No Raven Bot `{bot_id}` to remove")
		raven_user = bot_id if frappe.db.exists(RAVEN_USER, {"name": bot_id, "type": "Bot"}) else None
	else:
		raven_user = frappe.db.get_value(RAVEN_BOT, bot_id, "raven_user")
		frappe.log(f"Removing Raven Bot `{bot_id}`")
		frappe.delete_doc(RAVEN_BOT, bot_id, ignore_permissions=True)

	if raven_user and frappe.db.exists(RAVEN_USER, raven_user):
		delete_bot_raven_user(raven_user)


def delete_bot_raven_user(raven_user: str):
	"""Delete a bot's Raven User, or disable it if other records (such as bot messages) still link to it."""
	messages_before = len(frappe.local.message_log)
	frappe.db.savepoint("delete_bot_raven_user")
	try:
		frappe.delete_doc(RAVEN_USER, raven_user, ignore_permissions=True)
		frappe.log(f"Removed Raven User `{raven_user}`")
	except frappe.LinkExistsError:
		# Raven User.on_trash already ran (channel memberships etc.); undo it and only disable the user
		frappe.db.rollback(save_point="delete_bot_raven_user")
		del frappe.local.message_log[messages_before:]  # drop the "linked with" error message
		frappe.db.set_value(RAVEN_USER, raven_user, {"enabled": 0, "bot": None})
		frappe.log(f"Raven User `{raven_user}` is still linked (bot messages); disabled it instead")


def clear_raven_user_list_cache():
	"""Clear Raven's cached user list now and again after this transaction commits.

	Raven caches `raven.api.raven_users.get_users` (the list every chat app reads names from) and clears
	it when a Raven User is saved, but before the transaction commits. A request that reads the list in
	between caches the old rows (for example a new bot's Raven User still named after the bot ID), and
	they stay until the next Raven User save. Clearing again after commit drops that stale copy.
	"""
	from raven.api.raven_users import get_users

	get_users.clear_cache()
	frappe.db.after_commit.add(get_users.clear_cache)
