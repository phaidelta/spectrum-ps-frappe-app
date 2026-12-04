from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps.spectrum_ps.doc_events import sales_order


class TestRealtorTemplates(IntegrationTestCase):
	def _pick(self, party_doctype, realtor_template_id):
		with patch.object(sales_order, "_get_party_name", return_value="Jane Realtor"):
			return sales_order._template_for_party(
				party_doctype, "P-1", "HX-CUSTOMER", realtor_template_id, "Ann Customer"
			)

	def test_customer_gets_customer_template_with_own_name(self):
		self.assertEqual(
			self._pick("Customer", "HX-REALTOR"), ("HX-CUSTOMER", {"customer_name": "Jane Realtor"})
		)

	def test_realtor_gets_realtor_template_with_both_names(self):
		self.assertEqual(
			self._pick("Realtor", "HX-REALTOR"),
			("HX-REALTOR", {"realtor_name": "Jane Realtor", "customer_name": "Ann Customer"}),
		)

	def test_realtor_falls_back_to_customer_template_until_configured(self):
		self.assertEqual(self._pick("Realtor", ""), ("HX-CUSTOMER", {"customer_name": "Jane Realtor"}))

	def test_welcome_uses_realtor_template_for_realtors(self):
		doc = frappe._dict(name="TKT-1", customer="CUST-1", customer_name="Ann Customer")
		parties = [("Customer", "CUST-1"), ("Realtor", "RLT-1")]
		with (
			patch.object(sales_order, "get_sales_order_parties", return_value=parties),
			patch.object(sales_order, "_get_party_name", side_effect=lambda dt, name: name),
			patch.object(sales_order, "post_whatsapp_notification_note"),
			patch.object(sales_order, "enqueue_outbound_sales_order_whatsapp_template") as enqueue,
		):
			sales_order._enqueue_template_to_parties(
				doc, "HX-CUSTOMER", "msg", {"order_id": "TKT-1"}, realtor_template_id="HX-REALTOR"
			)

		sent = {
			c.args[1]: (c.kwargs["template_id"], c.kwargs["content_variables"])
			for c in enqueue.call_args_list
		}
		self.assertEqual(sent["CUST-1"], ("HX-CUSTOMER", {"order_id": "TKT-1", "customer_name": "CUST-1"}))
		self.assertEqual(
			sent["RLT-1"],
			("HX-REALTOR", {"order_id": "TKT-1", "realtor_name": "RLT-1", "customer_name": "Ann Customer"}),
		)
