"""Give every Customer and Realtor bot's Raven User the party's real name.

Chat apps read a bot sender's name from its Raven User. Some realtor bots' Raven Users still carry the
bot ID (`RLT-00005`), which Raven sets when it creates the bot, so chats showed the ID instead of the
realtor's name. This makes sure every realtor has a linked bot and resyncs the names of all realtor and
customer bots. It is safe to run again.
"""

import frappe

from spectrum_ps.logger import log_error
from spectrum_ps.raven_bots import clear_raven_user_list_cache
from spectrum_ps.spectrum_ps.doc_events.customer import sync_customer_raven_user
from spectrum_ps.spectrum_ps.doctype.realtor.realtor import sync_realtor_raven_user


def execute():
	for name in frappe.get_all("Realtor", pluck="name"):
		try:
			frappe.get_doc("Realtor", name).ensure_raven_bot()
		except Exception:
			log_error(
				title="Resync realtor bot name failed", message=f"Realtor: {name}\n{frappe.get_traceback()}"
			)

	for bot in frappe.get_all(
		"Customer", filters={"custom_raven_bot": ["is", "set"]}, pluck="custom_raven_bot"
	):
		if not frappe.db.exists("Raven Bot", bot):
			continue
		try:
			sync_customer_raven_user(frappe._dict(name=bot))
		except Exception:
			log_error(
				title="Resync customer bot name failed", message=f"Raven Bot: {bot}\n{frappe.get_traceback()}"
			)

	clear_raven_user_list_cache()
