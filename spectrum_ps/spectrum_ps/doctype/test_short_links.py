from unittest.mock import patch
from urllib.parse import urlsplit

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime, set_request
from frappe.website.serve import get_response

from spectrum_ps.utils import get_document_pdf_link

SETTINGS = "Spectrum PS Ticket Settings"


class TestShortLinks(IntegrationTestCase):
	def setUp(self):
		self.doc = frappe.get_doc({"doctype": "ToDo", "description": "Short link test"}).insert()

	def _create(self, expiry_minutes=0):
		frappe.db.set_single_value(SETTINGS, "pdf_link_expiry_minutes", expiry_minutes)
		path = urlsplit(get_document_pdf_link(self.doc)).path
		return path, frappe.get_doc("Short Link", path.removeprefix("/d/"))

	def _open(self, path):
		set_request(method="GET", path=path)
		# Only the HTML to PDF step is replaced, so Frappe's print permission checks still run
		with self.set_user("Guest"), patch("frappe.utils.pdf.get_pdf", return_value=b"%PDF-test"):
			return get_response()

	def test_link_is_short_and_opens_the_pdf_without_a_login(self):
		path, link = self._create()
		self.assertRegex(path, r"^/d/[a-z0-9]{12}$")
		self.assertEqual((link.reference_doctype, link.reference_name), ("ToDo", self.doc.name))

		response = self._open(path)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.mimetype, "application/pdf")
		self.assertEqual(response.data, b"%PDF-test")
		self.assertFalse(frappe.flags.ignore_print_permissions)

	def test_no_expiry_by_default(self):
		_path, link = self._create()
		self.assertIsNone(link.expires_on)

	def test_expiry_comes_from_ticket_settings(self):
		_path, link = self._create(expiry_minutes=30)
		seconds_left = (link.expires_on - now_datetime()).total_seconds()
		self.assertTrue(29 * 60 < seconds_left <= 30 * 60, seconds_left)

	def test_expired_link_does_not_open(self):
		path, link = self._create(expiry_minutes=30)
		self.assertEqual(self._open(path).status_code, 200)

		link.db_set("expires_on", add_to_date(now_datetime(), minutes=-1))
		response = self._open(path)
		self.assertEqual(response.status_code, 410)
		self.assertNotEqual(response.mimetype, "application/pdf")

	def test_unknown_code_is_not_found(self):
		self.assertEqual(self._open("/d/doesnotexist").status_code, 404)

	def test_short_link_does_not_block_deleting_its_document(self):
		self._create()
		self.doc.delete()
		self.assertFalse(frappe.db.exists("ToDo", self.doc.name))

	def test_out_of_range_expiry_is_refused(self):
		settings = frappe.get_doc(SETTINGS)
		for minutes in (-1, 11 * 365 * 24 * 60):
			settings.pdf_link_expiry_minutes = minutes
			with self.assertRaises(frappe.ValidationError):
				settings.save()
