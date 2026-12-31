from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request
from frappe.website.serve import get_response

from spectrum_ps.short_links import create_short_link
from spectrum_ps.utils import get_document_pdf_link


class TestShortLinks(IntegrationTestCase):
	def _open(self, path):
		set_request(method="GET", path=path)
		with self.set_user("Guest"):
			return get_response()

	def test_pdf_link_is_short_and_opens_the_pdf_with_its_key(self):
		doc = frappe.get_doc({"doctype": "ToDo", "description": "Short link test"}).insert()

		path = urlsplit(get_document_pdf_link(doc)).path
		self.assertRegex(path, r"^/d/[a-z0-9]{12}$")

		response = self._open(path)
		self.assertEqual(response.status_code, 302)

		target = urlsplit(response.headers["Location"])
		self.assertEqual(target.path, "/api/method/frappe.utils.print_format.download_pdf")
		params = parse_qs(target.query)
		self.assertEqual((params["doctype"], params["name"]), (["ToDo"], [doc.name]))
		self.assertTrue(
			frappe.db.exists(
				"Document Share Key",
				{"reference_doctype": "ToDo", "reference_docname": doc.name, "key": params["key"][0]},
			)
		)

	def test_unknown_code_is_not_found(self):
		self.assertEqual(self._open("/d/doesnotexist").status_code, 404)

	def test_targets_on_other_sites_are_refused(self):
		for target in ("https://example.com/", "//example.com/", "/\\example.com/"):
			with self.assertRaises(frappe.ValidationError):
				create_short_link(target)
