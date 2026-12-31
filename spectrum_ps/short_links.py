"""Short links (`/d/<code>`) that open a document's PDF without logging in, sent to customers on WhatsApp."""

import frappe
from frappe.utils import add_to_date, cint, get_url, now_datetime
from frappe.utils.print_format import download_pdf
from frappe.utils.response import build_response
from frappe.website.page_renderers.base_renderer import BaseRenderer

ROUTE_PREFIX = "d/"
TICKET_SETTINGS_DOCTYPE = "Spectrum PS Ticket Settings"


def create_pdf_short_link(doctype: str, name: str) -> str:
	"""Full short URL of a document's PDF.

	Expires after the Ticket Settings "PDF link expiry (minutes)" as set now; 0 means it never expires.
	"""
	minutes = cint(frappe.db.get_single_value(TICKET_SETTINGS_DOCTYPE, "pdf_link_expiry_minutes"))
	link = frappe.get_doc(
		{
			"doctype": "Short Link",
			"reference_doctype": doctype,
			"reference_name": name,
			"expires_on": add_to_date(now_datetime(), minutes=minutes) if minutes > 0 else None,
		}
	).insert(ignore_permissions=True)
	return get_url(f"/{ROUTE_PREFIX}{link.name}")


class ShortLinkRenderer(BaseRenderer):
	"""Serves the PDF at `/d/<code>`. Unknown codes are left to Frappe, which answers with its 404 page.

	The PDF is served here instead of redirecting to a longer URL, which would keep working after the
	short link expires.
	"""

	def can_render(self):
		if not self.path.startswith(ROUTE_PREFIX):
			return False

		self.link = frappe.db.get_value(
			"Short Link",
			self.path.removeprefix(ROUTE_PREFIX),
			["reference_doctype", "reference_name", "expires_on"],
			as_dict=True,
		)
		return bool(self.link)

	def render(self):
		if self.link.expires_on and self.link.expires_on <= now_datetime():
			raise frappe.LinkExpired

		# The unguessable code stands in for the print permission, for this one document only
		previous = frappe.flags.ignore_print_permissions
		frappe.flags.ignore_print_permissions = True
		try:
			download_pdf(self.link.reference_doctype, self.link.reference_name)
		finally:
			frappe.flags.ignore_print_permissions = previous

		response = build_response()
		# Do not let a browser or proxy keep a copy that outlives the link
		response.headers["Cache-Control"] = "private, no-store"
		return response
