"""Short links (`/d/<code>`) for long URLs of this site that are sent to customers on WhatsApp."""

import frappe
from frappe.utils import get_url
from frappe.website.page_renderers.base_renderer import BaseRenderer
from frappe.website.page_renderers.redirect_page import RedirectPage

ROUTE_PREFIX = "d/"


def create_short_link(target: str) -> str:
	"""Full short URL that redirects to `target`, a path on this site."""
	link = frappe.get_doc({"doctype": "Short Link", "target": target}).insert(ignore_permissions=True)
	return get_url(f"/{ROUTE_PREFIX}{link.name}")


class ShortLinkRenderer(BaseRenderer):
	"""Redirects `/d/<code>`. Unknown codes are left to Frappe, which answers with its 404 page.

	The code grants nothing by itself: the target still checks its own access key and expiry.
	"""

	def can_render(self):
		if not self.path.startswith(ROUTE_PREFIX):
			return False

		self.target = frappe.db.get_value("Short Link", self.path.removeprefix(ROUTE_PREFIX), "target")
		return bool(self.target)

	def render(self):
		frappe.flags.redirect_location = self.target
		# Temporary, so browsers do not remember it after the link is removed
		return RedirectPage(self.path, 302).render()
