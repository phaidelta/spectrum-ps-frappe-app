import json

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import api

REALTOR_EMAIL_FIELD = "email_id,custom_other_linked_customers"


class TestOrderEmails(IntegrationTestCase):
	def test_order_email_comes_from_the_order_details(self):
		self.assertEqual(api._get_order_email({"email_id": " new@example.com "}), "new@example.com")
		self.assertEqual(api._get_order_email({"email": "other@example.com"}), "other@example.com")
		self.assertIsNone(api._get_order_email({"email_id": "not-an-email"}))
		self.assertIsNone(api._get_order_email({}))

	def test_realtor_notifications_email_each_realtor_row(self):
		path = frappe.get_app_path("spectrum_ps", "fixtures", "notification.json")
		with open(path) as f:
			notifications = {n["name"]: n for n in json.load(f)}

		for name in ("Sales Order Created - Realtor", "Sales Order Completed - Realtor"):
			notification = notifications[name]
			self.assertEqual(notification["document_type"], "Sales Order")
			self.assertEqual(
				[r["receiver_by_document_field"] for r in notification["recipients"]], [REALTOR_EMAIL_FIELD]
			)
