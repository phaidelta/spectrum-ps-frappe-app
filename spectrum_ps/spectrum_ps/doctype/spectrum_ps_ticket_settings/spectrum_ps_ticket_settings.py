import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

MAX_PDF_LINK_EXPIRY_MINUTES = 10 * 365 * 24 * 60


class SpectrumPSTicketSettings(Document):
	def validate(self):
		# Negative values are refused by the field itself
		if cint(self.pdf_link_expiry_minutes) > MAX_PDF_LINK_EXPIRY_MINUTES:
			frappe.throw(_("PDF links can expire after 10 years at most. Use 0 for no expiry."))
