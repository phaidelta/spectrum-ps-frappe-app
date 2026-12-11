from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from twilio.base.exceptions import TwilioRestException

from spectrum_ps.config import twilio_templates
from spectrum_ps.config.twilio_templates import (
	TEMPLATE_ORDER_COMPLETE,
	TEMPLATE_REALTOR_ORDER_COMPLETE,
	TICKET_SETTINGS_DOCTYPE,
	get_template_id,
)
from spectrum_ps.integrations import twilio
from spectrum_ps.spectrum_ps.doc_events import sales_order


class TestTwilioTemplateSettings(IntegrationTestCase):
	def _get(self, template, value, **kwargs):
		with (
			patch.object(twilio_templates.frappe.db, "get_single_value", return_value=value) as read,
			patch.object(twilio_templates, "log_error") as log_error,
		):
			result = get_template_id(template, **kwargs)
		read.assert_called_once_with(TICKET_SETTINGS_DOCTYPE, template)
		return result, log_error

	def test_every_template_has_a_settings_field(self):
		meta = frappe.get_meta(TICKET_SETTINGS_DOCTYPE)
		for name in dir(twilio_templates):
			if name.startswith("TEMPLATE_"):
				field = meta.get_field(getattr(twilio_templates, name))
				self.assertIsNotNone(field, name)
				self.assertEqual(field.fieldtype, "Data")
				self.assertFalse(field.reqd)

	def test_set_template_is_returned_stripped(self):
		value, log_error = self._get(TEMPLATE_ORDER_COMPLETE, " HX123 ")
		self.assertEqual(value, "HX123")
		self.assertFalse(log_error.called)

	def test_missing_template_logs_an_error(self):
		value, log_error = self._get(TEMPLATE_ORDER_COMPLETE, None, context="Sales Order: TKT-1")
		self.assertEqual(value, "")
		log_error.assert_called_once()
		self.assertIn("TKT-1", log_error.call_args.kwargs["message"])

	def test_missing_template_is_not_logged_when_asked(self):
		value, log_error = self._get(TEMPLATE_ORDER_COMPLETE, "", log_missing=False)
		self.assertEqual(value, "")
		self.assertFalse(log_error.called)

	def test_missing_realtor_template_is_not_an_error(self):
		value, log_error = self._get(TEMPLATE_REALTOR_ORDER_COMPLETE, "")
		self.assertEqual(value, "")
		self.assertFalse(log_error.called)

	def test_ticket_notification_is_skipped_without_a_customer_template(self):
		doc = frappe._dict(name="TKT-1", customer="CUST-1", customer_name="Ann")
		parties = [("Customer", "CUST-1"), ("Realtor", "RLT-1")]
		with (
			patch.object(sales_order, "get_sales_order_parties", return_value=parties),
			patch.object(sales_order, "_get_party_name", side_effect=lambda dt, name: name),
			patch.object(sales_order, "post_whatsapp_notification_note") as note,
			patch.object(sales_order, "enqueue_outbound_sales_order_whatsapp_template") as enqueue,
		):
			# No customer template; realtors still get theirs
			sales_order._send_template_to_parties(
				doc, "", "msg", {}, event_label="Ticket completed", realtor_template_id="HX-REALTOR"
			)
		self.assertEqual([c.args[1] for c in enqueue.call_args_list], ["RLT-1"])
		self.assertEqual(note.call_args.args[2], [("Realtor", "RLT-1")])

		with (
			patch.object(sales_order, "get_sales_order_parties", return_value=parties),
			patch.object(sales_order, "_get_party_name", side_effect=lambda dt, name: name),
			patch.object(sales_order, "post_whatsapp_notification_note") as note,
			patch.object(sales_order, "enqueue_outbound_sales_order_whatsapp_template") as enqueue,
		):
			sales_order._send_template_to_parties(doc, "", "msg", {}, event_label="Ticket completed")
		self.assertFalse(enqueue.called)
		self.assertFalse(note.called)

	def test_closed_window_without_reach_out_template_logs_and_skips(self):
		client = MagicMock()
		client.messages.create.side_effect = TwilioRestException(
			400, "uri", msg="outside window", code=twilio.TWILIO_ERROR_OUTSIDE_CSW
		)
		with patch.object(twilio, "log_error") as log_error:
			result = twilio.send_message_with_fallback(
				client, "whatsapp:+1", "whatsapp:+2", freeform_text="hi", template={"content_sid": ""}
			)
		self.assertIsNone(result)
		self.assertEqual(client.messages.create.call_count, 1)
		log_error.assert_called_once()
