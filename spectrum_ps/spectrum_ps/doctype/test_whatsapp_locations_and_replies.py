from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import customer_bot, whatsapp_context
from spectrum_ps.spectrum_ps.doc_events import raven_message

# Shaped like the location webhook Twilio sent on 2026-12-03 (identifiers removed)
LOCATION_FORM = {
	"Latitude": "19.0760",
	"Longitude": "72.8777",
	"MessageType": "location",
	"NumMedia": "0",
	"Body": "",
	"MessageSid": "SM-LOC",
	"From": "whatsapp:+15550001111",
}

PLACE_FORM = {**LOCATION_FORM, "Label": "Spectrum Office", "Address": "1 Main St, Mumbai"}


def make_customer(name, customer_name=None, active_sales_order=None):
	return frappe._dict(
		doctype="Customer",
		name=name,
		customer_name=customer_name or name,
		custom_active_sales_order=active_sales_order,
	)


def make_realtor(name, realtor_name=None, active_sales_order=None):
	return frappe._dict(
		doctype="Realtor", name=name, realtor_name=realtor_name or name, active_sales_order=active_sales_order
	)


class TestInboundLocation(IntegrationTestCase):
	def test_location_payload_is_read(self):
		location = whatsapp_context.get_inbound_location(PLACE_FORM)

		self.assertEqual(location.latitude, "19.0760")
		self.assertEqual(location.longitude, "72.8777")
		self.assertEqual(whatsapp_context.location_title(location), "Spectrum Office, 1 Main St, Mumbai")
		self.assertEqual(
			whatsapp_context.location_maps_url(location),
			"https://www.google.com/maps/search/?api=1&query=19.0760,72.8777",
		)

	def test_plain_current_location_is_called_location(self):
		location = whatsapp_context.get_inbound_location(LOCATION_FORM)
		self.assertEqual(whatsapp_context.location_title(location), "Location")

	def test_non_location_or_bad_coordinates_are_ignored(self):
		self.assertIsNone(whatsapp_context.get_inbound_location({"Body": "hi"}))
		self.assertIsNone(whatsapp_context.get_inbound_location({"Latitude": "abc", "Longitude": "1"}))
		self.assertIsNone(whatsapp_context.get_inbound_location({"Latitude": "95", "Longitude": "1"}))

	def test_location_is_posted_as_a_map_link(self):
		bot = MagicMock()
		bot.send_message.return_value = "RM-1"
		location = whatsapp_context.get_inbound_location(PLACE_FORM)

		posted = customer_bot.post_whatsapp_message_to_channel(bot, "CH-1", PLACE_FORM, "", location=location)

		text = bot.send_message.call_args.kwargs["text"]
		self.assertIn("📍 Spectrum Office, 1 Main St, Mumbai", text)
		self.assertIn('href="https://www.google.com/maps/search/?api=1&amp;query=19.0760,72.8777"', text)
		self.assertEqual(len(posted), 1)
		self.assertEqual(posted[0].location, location)
		self.assertIsNone(posted[0].text)

	def test_persistent_action_uses_the_address(self):
		location = whatsapp_context.get_inbound_location(PLACE_FORM)
		self.assertEqual(
			whatsapp_context.location_persistent_action(location), "geo:19.0760,72.8777|1 Main St, Mumbai"
		)


class TestInboundReply(IntegrationTestCase):
	def test_reply_to_a_known_message_becomes_a_raven_reply(self):
		bot = SimpleNamespace(raven_user="CUST-A", send_message=MagicMock())
		inserted = {}

		def get_doc(values):
			inserted.update(values)
			return SimpleNamespace(name="RM-9", insert=lambda **kwargs: None)

		with patch.object(customer_bot.frappe, "get_doc", side_effect=get_doc):
			posted = customer_bot.post_whatsapp_message_to_channel(
				bot,
				"CH-1",
				{"NumMedia": "0"},
				"Yes, 4pm works",
				reply=frappe._dict(raven_message="RM-1", quoted_text=None),
			)

		bot.send_message.assert_not_called()
		self.assertEqual(inserted["is_reply"], 1)
		self.assertEqual(inserted["linked_message"], "RM-1")
		self.assertEqual(inserted["bot"], "CUST-A")
		self.assertEqual(inserted["text"], "Yes, 4pm works")
		self.assertEqual(posted[0].reply_to, "RM-1")
		self.assertEqual(posted[0].text, "Yes, 4pm works")

	def test_reply_to_an_unknown_message_quotes_its_text(self):
		bot = MagicMock()
		bot.send_message.return_value = "RM-2"

		posted = customer_bot.post_whatsapp_message_to_channel(
			bot,
			"CH-1",
			{"NumMedia": "0"},
			"Thanks",
			reply=frappe._dict(raven_message=None, quoted_text="Your technician is on the way"),
		)

		text = bot.send_message.call_args.kwargs["text"]
		self.assertEqual(text, "<blockquote><p>Your technician is on the way</p></blockquote>Thanks")
		self.assertEqual(posted[0].quoted_text, "Your technician is on the way")
		self.assertEqual(posted[0].text, "Thanks")

	def test_original_is_found_by_sid_in_the_same_channel(self):
		def get_all(doctype, **kwargs):
			return ["RM-OUT"] if doctype == whatsapp_context.OUTBOUND_QUEUE else []

		with (
			patch.object(whatsapp_context.frappe, "get_all", side_effect=get_all),
			patch.object(whatsapp_context.frappe.db, "get_value", return_value="CH-1"),
		):
			reply = whatsapp_context.get_inbound_reply({"OriginalRepliedMessageSid": "SM-OUT"}, "CH-1")

		self.assertEqual(reply.raven_message, "RM-OUT")
		self.assertIsNone(reply.quoted_text)

	def test_original_in_another_channel_falls_back_to_its_text(self):
		with (
			patch.object(whatsapp_context.frappe, "get_all", return_value=["RM-OLD"]),
			patch.object(whatsapp_context.frappe.db, "get_value", return_value="CH-OLD"),
			patch.object(whatsapp_context, "get_original_message_body", return_value="Old ticket text"),
		):
			reply = whatsapp_context.get_inbound_reply({"OriginalRepliedMessageSid": "SM-OLD"}, "CH-1")

		self.assertIsNone(reply.raven_message)
		self.assertEqual(reply.quoted_text, "Old ticket text")

	def test_not_a_reply(self):
		reply = whatsapp_context.get_inbound_reply({"Body": "hi"}, "CH-1")
		self.assertIsNone(reply.raven_message)
		self.assertIsNone(reply.quoted_text)


class TestWhatsAppQuotes(IntegrationTestCase):
	def test_body_puts_the_quote_between_sender_and_text(self):
		self.assertEqual(
			raven_message.format_whatsapp_body("Sam", "At 4pm", "> Ann Lee (Customer): When?"),
			"*Sam*:\n> Ann Lee (Customer): When?\nAt 4pm",
		)
		self.assertEqual(
			raven_message.format_whatsapp_body("Sam", None, "> Ann: When?"), "*Sam*:\n> Ann: When?"
		)

	def test_quote_of_a_customer_message_names_the_customer(self):
		message = frappe._dict(
			text="<p>When will the technician come? I need to be home and the gate is locked until six in the evening</p>",
			message_type="Text",
			file=None,
			owner="Administrator",
			bot="CUST-A",
		)
		with (
			patch.object(whatsapp_context.frappe.db, "get_value", return_value=message),
			patch.object(whatsapp_context, "get_bot_party", return_value=make_customer("CUST-A", "Ann Lee")),
		):
			quote = whatsapp_context.whatsapp_quote_for_raven_message("RM-1")

		self.assertTrue(quote.startswith("> Ann Lee (Customer): When will the technician come?"))
		self.assertTrue(quote.endswith("…"))
		self.assertLessEqual(
			len(quote), len("> Ann Lee (Customer): ") + whatsapp_context.QUOTE_SNIPPET_LENGTH
		)

	def test_quote_of_a_photo_without_caption(self):
		message = frappe._dict(text=None, message_type="Image", file="/x.jpg", owner="sam@x", bot=None)

		real_get_value = frappe.db.get_value

		def get_value(*args, **kwargs):
			doctype = args[0] if args else kwargs.get("doctype")
			if doctype == "Raven Message":
				return message
			if doctype == "User":
				return {"first_name": "Sam"}
			# Frappe loads DocType metadata through here too when it is not cached yet
			return real_get_value(*args, **kwargs)

		with patch.object(whatsapp_context.frappe.db, "get_value", side_effect=get_value):
			self.assertEqual(whatsapp_context.whatsapp_quote_for_raven_message("RM-1"), "> Sam: 📷 Photo")

	def test_staff_reply_is_sent_with_a_quote(self):
		doc = frappe._dict(
			name="MSG-1",
			channel_id="CH-1",
			owner="sam@x",
			message_type="Text",
			text="<p>At 4pm</p>",
			is_reply=1,
			linked_message="RM-1",
		)
		so = frappe._dict(name="TKT-0001", customer="CUST-A")
		with (
			patch.object(
				raven_message,
				"_get_sales_order_and_recipients",
				return_value=(so, make_customer("CUST-A", active_sales_order="TKT-0001"), []),
			),
			patch.object(
				raven_message.frappe,
				"get_doc",
				return_value=SimpleNamespace(first_name="Sam", full_name="Sam", name="sam@x"),
			),
			patch.object(raven_message, "whatsapp_quote_for_raven_message", return_value="> Ann: When?"),
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			raven_message.send_outbound_whatsapp(doc)

		self.assertEqual(enqueue.call_args.kwargs["body"], "*Sam*:\n> Ann: When?\nAt 4pm")
		self.assertEqual(enqueue.call_args.kwargs["template"]["content_variables"]["agent_message"], "At 4pm")


class TestRelayLocationsAndReplies(IntegrationTestCase):
	def _relay(self, messages):
		customer = make_customer("CUST-A", "Ann Lee", "TKT-0001")
		realtor = make_realtor("RLT-1", "Jane", "TKT-0001")
		so = frappe._dict(
			name="TKT-0001", customer="CUST-A", custom_other_linked_customers=[frappe._dict(link="RLT-1")]
		)
		docs = {("Customer", "CUST-A"): customer, ("Realtor", "RLT-1"): realtor}

		with (
			patch.object(
				raven_message.frappe,
				"get_doc",
				side_effect=lambda doctype, name: so if doctype == "Sales Order" else docs[(doctype, name)],
			),
			patch.object(raven_message, "set_active_sales_order"),
			patch.object(
				raven_message,
				"whatsapp_quote_for_raven_message",
				side_effect=lambda raven_message_id: "> Sam: At 4pm?" if raven_message_id else None,
			),
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			raven_message.relay_whatsapp_message_to_parties("TKT-0001", customer, messages)
		return enqueue

	def test_location_is_relayed_as_a_pin(self):
		location = whatsapp_context.get_inbound_location(PLACE_FORM)
		enqueue = self._relay([frappe._dict(name="RM-1", text=None, file=None, location=location)])

		kwargs = enqueue.call_args.kwargs
		self.assertEqual(kwargs["location"], dict(location))
		self.assertEqual(kwargs["body"], "*Ann Lee (Customer)*")
		self.assertIn(
			"shared a location: Spectrum Office, 1 Main St, Mumbai: https://www.google.com/maps",
			kwargs["template"]["content_variables"]["agent_message"],
		)

	def test_reply_is_relayed_with_a_quote(self):
		enqueue = self._relay([frappe._dict(name="RM-2", text="Yes", file=None, reply_to="RM-1")])
		self.assertEqual(enqueue.call_args.kwargs["body"], "*Ann Lee (Customer)*:\n> Sam: At 4pm?\nYes")

	def test_reply_to_a_template_is_relayed_with_its_text(self):
		enqueue = self._relay([frappe._dict(name="RM-2", text="Ok", file=None, quoted_text="Paid, thanks")])
		self.assertEqual(enqueue.call_args.kwargs["body"], "*Ann Lee (Customer)*:\n> Paid, thanks\nOk")


class TestLocationDelivery(IntegrationTestCase):
	def test_location_is_sent_as_a_pin_and_logged_with_its_sid(self):
		location = dict(whatsapp_context.get_inbound_location(PLACE_FORM))
		with (
			patch.object(raven_message.frappe.cache, "get_value", return_value=None),
			patch.object(raven_message.frappe.cache, "set_value"),
			patch.object(raven_message.frappe.db, "get_value", return_value="+15550001111"),
			patch.object(raven_message, "send_whatsapp_message", return_value="SM-OUT") as send,
			patch.object(raven_message, "record_outbound_message") as record,
		):
			raven_message.deliver_to_whatsapp(
				"RM-1",
				"TKT-0001",
				"RLT-1",
				body="*Ann Lee (Customer)*",
				party_doctype="Realtor",
				location=location,
			)

		kwargs = send.call_args.kwargs
		self.assertEqual(kwargs["persistent_action"], "geo:19.0760,72.8777|1 Main St, Mumbai")
		self.assertEqual(kwargs["body"], "Ann Lee (Customer): Spectrum Office, 1 Main St, Mumbai")
		self.assertEqual(record.call_args.args, ("RM-1", "RLT-1", "Realtor", kwargs["body"], "SM-OUT"))

	def test_text_delivery_is_logged_with_its_sid(self):
		with (
			patch.object(raven_message.frappe.cache, "get_value", return_value=None),
			patch.object(raven_message.frappe.cache, "set_value"),
			patch.object(raven_message.frappe.db, "get_value", return_value="+15550001111"),
			patch.object(raven_message, "send_whatsapp_message", return_value="SM-TXT") as send,
			patch.object(raven_message, "record_outbound_message") as record,
		):
			raven_message.deliver_to_whatsapp("RM-1", "TKT-0001", "CUST-A", body="*Sam*:\nhi")

		self.assertIsNone(send.call_args.kwargs["persistent_action"])
		record.assert_called_once_with("RM-1", "CUST-A", "Customer", "*Sam*:\nhi", "SM-TXT")
