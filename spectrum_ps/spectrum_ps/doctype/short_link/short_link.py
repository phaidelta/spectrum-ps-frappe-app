import secrets
import string

import frappe
from frappe import _
from frappe.model.document import Document

CODE_LENGTH = 12
# Lowercase only: names are compared case-insensitively in MariaDB, so mixed case would add no strength
CODE_ALPHABET = string.ascii_lowercase + string.digits


class ShortLink(Document):
	def autoname(self):
		"""The name is the code in the URL. It opens customer documents, so it must not be guessable."""
		self.name = "".join(secrets.choice(CODE_ALPHABET) for _i in range(CODE_LENGTH))

	def validate(self):
		# Only paths on this site, so a short link can never send a customer to another website
		if not self.target.startswith("/") or self.target.startswith(("//", "/\\")):
			frappe.throw(_("Target must be a path on this site"))
