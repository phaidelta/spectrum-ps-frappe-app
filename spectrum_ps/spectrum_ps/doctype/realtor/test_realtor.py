from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doctype.realtor import realtor as realtor_module

# These tests build Realtor documents in memory. Creating test records for the linked Sales Order (and,
# through it, ERPNext stock documents) is unnecessary and fails on a bare test site.
IGNORE_TEST_RECORD_DEPENDENCIES = ["Sales Order", "Raven Bot"]


def make_realtor(**fields):
	return frappe.get_doc(
		{"doctype": "Realtor", "realtor_name": "Riley", "mobile_no": "+15550001111", **fields}
	)


class TestRealtorValidation(IntegrationTestCase):
	def test_mobile_no_is_normalised(self):
		doc = make_realtor(mobile_no="+1 (555) 000-1111")
		doc.validate()
		self.assertEqual(doc.mobile_no, "+15550001111")

	def test_invalid_mobile_no_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			make_realtor(mobile_no="abc").validate()

	def test_default_email_is_kept_in_the_list_and_duplicates_are_dropped(self):
		doc = make_realtor(
			email_id="riley@example.com",
			email_ids=[{"email_id": "old@example.com"}, {"email_id": "OLD@example.com"}, {"email_id": ""}],
		)
		doc.validate()
		self.assertEqual([row.email_id for row in doc.email_ids], ["old@example.com", "riley@example.com"])

	def test_first_listed_email_becomes_the_default(self):
		doc = make_realtor(email_ids=[{"email_id": "a@example.com"}])
		doc.validate()
		self.assertEqual(doc.email_id, "a@example.com")

	def test_add_email_only_adds_new_addresses(self):
		doc = make_realtor(email_id="a@example.com", email_ids=[{"email_id": "a@example.com"}])
		self.assertFalse(doc.add_email("A@example.com"))
		self.assertTrue(doc.add_email("b@example.com"))
		self.assertEqual([row.email_id for row in doc.email_ids], ["a@example.com", "b@example.com"])
		self.assertEqual(doc.email_id, "a@example.com")


class TestRealtorBot(IntegrationTestCase):
	def test_link_is_cleared_before_the_bot_is_deleted(self):
		doc = make_realtor(raven_bot="RLT-00001")
		calls = []

		with (
			patch.object(doc, "db_set", side_effect=lambda *args: calls.append(("unlink", *args))),
			patch.object(realtor_module.frappe.db, "exists", return_value=True),
			patch.object(
				realtor_module.frappe,
				"delete_doc",
				side_effect=lambda *args, **kwargs: calls.append(("delete", *args)),
			),
		):
			realtor_module.remove_realtor_bot(doc)

		self.assertEqual(calls, [("unlink", "raven_bot", None), ("delete", "Raven Bot", "RLT-00001")])

	def test_realtor_without_bot_is_left_alone(self):
		doc = make_realtor()
		with patch.object(realtor_module.frappe, "delete_doc") as delete:
			realtor_module.remove_realtor_bot(doc)
		delete.assert_not_called()
