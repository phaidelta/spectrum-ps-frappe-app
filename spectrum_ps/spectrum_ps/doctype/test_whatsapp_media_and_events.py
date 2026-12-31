from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import customer_bot, whatsapp_media
from spectrum_ps.spectrum_ps.doc_events import raven_message, sales_invoice, sales_order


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


class FakeMessage(frappe._dict):
	"""A Raven Message stand-in with the doc-before-save Frappe gives on_update handlers."""

	def __init__(self, before=None, **fields):
		super().__init__(**fields)
		self._before = before

	def get_doc_before_save(self):
		return self._before


AGENT = SimpleNamespace(first_name="Sam", full_name="Sam Agent", name="agent@example.com")


class TestStaffAttachmentsToWhatsApp(IntegrationTestCase):
	def _forward(self, handler, doc):
		so = frappe._dict(name="TKT-0001", customer="CUST-A")
		customer = make_customer("CUST-A", active_sales_order="TKT-0001")
		with (
			patch.object(raven_message, "_get_sales_order_and_recipients", return_value=(so, customer, [])),
			patch.object(raven_message.frappe, "get_doc", return_value=AGENT),
			patch.object(raven_message, "set_active_sales_order"),
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			handler(doc)
		return enqueue

	def test_upload_is_sent_once_raven_attaches_the_file(self):
		inserted = FakeMessage(
			name="MSG-1", channel_id="CH-1", owner=AGENT.name, message_type="File", text=None, file=None
		)
		self.assertFalse(self._forward(raven_message.send_outbound_whatsapp, inserted).called)

		updated = FakeMessage(
			before=inserted,
			name="MSG-1",
			channel_id="CH-1",
			owner=AGENT.name,
			message_type="Image",
			text="Before photo",
			file="/private/files/photo.jpg",
		)
		enqueue = self._forward(raven_message.send_outbound_whatsapp_attachment, updated)

		kwargs = enqueue.call_args.kwargs
		self.assertEqual(kwargs["file_url"], "/private/files/photo.jpg")
		self.assertEqual(kwargs["body"], "*Sam*:\nBefore photo")

	def test_attachment_without_caption_names_the_sender_only(self):
		doc = FakeMessage(
			name="MSG-2",
			channel_id="CH-1",
			owner=AGENT.name,
			message_type="Image",
			text="",
			file="/private/files/photo.png",
		)
		kwargs = self._forward(raven_message.send_outbound_whatsapp, doc).call_args.kwargs

		self.assertEqual(kwargs["body"], "*Sam*")
		self.assertEqual(kwargs["template"]["content_variables"]["agent_message"], "sent an image")

	def test_saving_a_message_that_already_had_its_file_does_not_resend(self):
		before = FakeMessage(file="/private/files/photo.jpg")
		doc = FakeMessage(
			before=before,
			name="MSG-3",
			channel_id="CH-1",
			owner=AGENT.name,
			message_type="Image",
			file="/private/files/photo.jpg",
		)
		self.assertFalse(self._forward(raven_message.send_outbound_whatsapp_attachment, doc).called)

	def test_messages_from_whatsapp_are_never_sent_back(self):
		doc = FakeMessage(
			name="MSG-4",
			channel_id="CH-1",
			message_type="Image",
			file="/private/files/a.jpg",
			is_bot_message=1,
		)
		self.assertFalse(self._forward(raven_message.send_outbound_whatsapp, doc).called)

	def test_attachment_with_caption_says_so_in_the_template(self):
		template = raven_message.reach_out_template("Sam", "Before photo", "/private/files/a.jpg")
		self.assertEqual(template["content_variables"]["agent_message"], "Before photo (sent an image)")

	def test_delivery_sends_the_media_link(self):
		template = raven_message.reach_out_template("Sam", None, "/private/files/a.pdf")
		with (
			patch.object(raven_message.frappe.cache, "get_value", return_value=None),
			patch.object(raven_message.frappe.cache, "set_value"),
			patch.object(raven_message.frappe.db, "get_value", return_value="+15550001111"),
			patch.object(raven_message, "get_public_media_url", return_value="https://x/m?token=t"),
			patch.object(raven_message, "send_whatsapp_message", return_value="SM1") as send,
			patch.object(raven_message, "record_outbound_message"),
		):
			raven_message.deliver_to_whatsapp(
				"MSG-5",
				"TKT-0001",
				"CUST-A",
				body="*Sam*",
				template=template,
				file_url="/private/files/a.pdf",
			)

		kwargs = send.call_args.kwargs
		self.assertEqual(kwargs["media_url"], "https://x/m?token=t")
		self.assertEqual(kwargs["template"], template)
		self.assertIsNotNone(kwargs["on_template_fallback"])

	def test_attachment_is_held_when_window_is_closed_and_sent_after_continue(self):
		cache = {}
		real_get_value = frappe.db.get_value

		def get_value(*args, **kwargs):
			doctype = args[0] if args else kwargs.get("doctype")
			if doctype == "Customer":
				return "+15550001111"
			# Frappe loads DocType metadata through here too when it is not cached yet
			return real_get_value(*args, **kwargs)

		with (
			patch.object(raven_message.frappe.cache, "get_value", side_effect=cache.get),
			patch.object(
				raven_message.frappe.cache,
				"set_value",
				side_effect=lambda key, value, **kwargs: cache.__setitem__(key, value),
			),
			patch.object(
				raven_message.frappe.cache, "delete_value", side_effect=lambda key: cache.pop(key, None)
			),
			patch.object(raven_message.frappe.db, "get_value", side_effect=get_value),
			patch.object(raven_message, "get_public_media_url", return_value="https://x/m?token=t"),
			patch.object(raven_message, "send_whatsapp_message") as send,
			patch.object(raven_message, "record_outbound_message"),
		):
			# Twilio says the window is closed: the template goes out and the fallback callback runs
			send.side_effect = lambda **kwargs: kwargs["on_template_fallback"]() or "SM-TEMPLATE"
			raven_message.deliver_to_whatsapp(
				"MSG-6",
				"TKT-0001",
				"CUST-A",
				body="*Sam*",
				template=raven_message.reach_out_template("Sam", None, "/private/files/a.jpg"),
				file_url="/private/files/a.jpg",
			)

			send.reset_mock(side_effect=True)
			send.return_value = "SM-MEDIA"
			raven_message.send_pending_attachments("CUST-A")
			raven_message.send_pending_attachments("CUST-A")  # nothing left the second time

		send.assert_called_once_with(to="+15550001111", body="*Sam*", media_url="https://x/m?token=t")

	def test_continue_button_sends_held_attachments(self):
		customer = make_customer("CUST-A")
		with patch.object(customer_bot.frappe, "enqueue") as enqueue:
			response = customer_bot.handle_incoming_message(
				{"ButtonPayload": "btn_reach_out_continue"}, customer
			)

		self.assertEqual(response, "")
		self.assertEqual(enqueue.call_args.kwargs["customer"], "CUST-A")
		self.assertEqual(enqueue.call_args.kwargs["party_doctype"], "Customer")
		self.assertTrue(enqueue.call_args.args[0].endswith("send_pending_attachments"))

	def test_realtor_held_attachments_are_kept_apart_from_a_customer_with_the_same_id(self):
		cache = {}
		with (
			patch.object(raven_message.frappe.cache, "get_value", side_effect=cache.get),
			patch.object(
				raven_message.frappe.cache,
				"set_value",
				side_effect=lambda key, value, **kwargs: cache.__setitem__(key, value),
			),
		):
			raven_message.hold_pending_attachment("X-1", "https://x/1", "*Sam*", "Realtor")
			raven_message.hold_pending_attachment("X-1", "https://x/2", "*Sam*", "Customer")

		self.assertEqual(len(cache), 2)


class TestWhatsAppAttachmentsToRaven(IntegrationTestCase):
	def test_each_attachment_is_a_message_and_the_text_is_the_first_caption(self):
		bot = MagicMock()
		bot.send_message.side_effect = ["RM-1", "RM-2"]
		files = [
			SimpleNamespace(file_url="/private/files/whatsapp-SM1-0.jpg"),
			SimpleNamespace(file_url="/private/files/whatsapp-SM1-1.pdf"),
		]
		form = {
			"MessageSid": "SM1",
			"NumMedia": "2",
			"MediaUrl0": "https://api.twilio.com/m0",
			"MediaContentType0": "image/jpeg",
			"MediaUrl1": "https://api.twilio.com/m1",
			"MediaContentType1": "application/pdf",
		}

		with (
			patch.object(customer_bot, "save_inbound_media", side_effect=files) as save,
			patch.object(customer_bot, "attach_file_to_message") as attach,
		):
			posted = customer_bot.post_whatsapp_message_to_channel(bot, "CH-1", form, "Leak here")

		self.assertEqual([p.name for p in posted], ["RM-1", "RM-2"])
		self.assertEqual(
			save.call_args_list[1].args, ("https://api.twilio.com/m1", "application/pdf", "SM1", 1)
		)
		first, second = bot.send_message.call_args_list
		self.assertEqual(first.kwargs, {"channel_id": "CH-1", "text": "Leak here", "file": files[0].file_url})
		self.assertIsNone(second.kwargs["text"])
		self.assertEqual(attach.call_count, 2)

	def test_failed_download_still_posts_the_text_with_a_note(self):
		bot = MagicMock()
		bot.send_message.return_value = "RM-1"
		form = {"MessageSid": "SM2", "NumMedia": "1", "MediaUrl0": "https://api.twilio.com/m0"}

		with (
			patch.object(customer_bot, "save_inbound_media", side_effect=Exception("boom")),
			patch.object(customer_bot.frappe, "log_error") as log_error,
		):
			posted = customer_bot.post_whatsapp_message_to_channel(bot, "CH-1", form, "See photo")

		log_error.assert_called_once()
		self.assertEqual(len(posted), 1)
		self.assertIn("See photo", bot.send_message.call_args.kwargs["text"])
		self.assertIn("could not be received", bot.send_message.call_args.kwargs["text"])

	def test_plain_text_is_one_message(self):
		bot = MagicMock()
		bot.send_message.return_value = "RM-1"

		posted = customer_bot.post_whatsapp_message_to_channel(bot, "CH-1", {"NumMedia": "0"}, "Hello")

		bot.send_message.assert_called_once_with(channel_id="CH-1", text="Hello")
		self.assertEqual(posted, [frappe._dict(name="RM-1", text="Hello", file=None)])


class TestRelayBetweenParties(IntegrationTestCase):
	def _relay(self, sender, parties, so_customer="CUST-A"):
		so = frappe._dict(
			name="TKT-0001",
			customer=so_customer,
			custom_other_linked_customers=[
				frappe._dict(link=doc.name) for doc in parties if doc.doctype == "Realtor"
			],
		)
		docs = {(doc.doctype, doc.name): doc for doc in parties}

		def get_doc(doctype, name):
			return so if doctype == "Sales Order" else docs[(doctype, name)]

		messages = [frappe._dict(name="RM-1", text="<p>Gate code 1234</p>", file=None)]
		with (
			patch.object(raven_message.frappe, "get_doc", side_effect=get_doc),
			patch.object(raven_message, "set_active_sales_order") as set_active,
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			raven_message.relay_whatsapp_message_to_parties("TKT-0001", sender, messages)
		return enqueue, set_active

	@staticmethod
	def _recipients(enqueue):
		return [(c.kwargs["party_doctype"], c.kwargs["customer"]) for c in enqueue.call_args_list]

	def test_realtor_message_reaches_customer_and_other_realtors_with_label(self):
		realtor = make_realtor("RLT-1", "Jane Doe", "TKT-0001")
		other_realtor = make_realtor("RLT-2", "Bob Roe", "TKT-0009")
		parties = [make_customer("CUST-A", "Ann Lee", "TKT-0001"), realtor, other_realtor]

		enqueue, set_active = self._relay(realtor, parties)

		self.assertEqual(self._recipients(enqueue), [("Customer", "CUST-A"), ("Realtor", "RLT-2")])
		self.assertEqual(enqueue.call_args.kwargs["body"], "*Jane Doe (Realtor)*:\nGate code 1234")
		self.assertEqual(
			enqueue.call_args.kwargs["template"]["content_variables"]["agent_name"], "Jane Doe (Realtor)"
		)
		set_active.assert_called_once_with(other_realtor, "TKT-0001")

	def test_customer_message_reaches_every_realtor_labelled_customer(self):
		customer = make_customer("CUST-A", "Ann Lee", "TKT-0001")
		parties = [
			customer,
			make_realtor("RLT-1", "Jane", "TKT-0001"),
			make_realtor("RLT-2", "Bob", "TKT-0001"),
		]

		enqueue, _ = self._relay(customer, parties)

		self.assertEqual(self._recipients(enqueue), [("Realtor", "RLT-1"), ("Realtor", "RLT-2")])
		self.assertTrue(enqueue.call_args.kwargs["body"].startswith("*Ann Lee (Customer)*"))

	def test_realtor_with_the_same_id_as_the_customer_is_still_a_separate_party(self):
		customer = make_customer("SAME", "Ann", "TKT-0001")
		realtor = make_realtor("SAME", "Jane", "TKT-0001")

		enqueue, _ = self._relay(realtor, [customer, realtor], so_customer="SAME")

		self.assertEqual(self._recipients(enqueue), [("Customer", "SAME")])

	def test_customer_on_another_active_ticket_is_skipped(self):
		realtor = make_realtor("RLT-1", "Jane", "TKT-0001")
		parties = [make_customer("CUST-A", "Ann", "TKT-0007"), realtor]

		enqueue, set_active = self._relay(realtor, parties)

		self.assertFalse(enqueue.called)
		self.assertFalse(set_active.called)


class TestMediaLinks(IntegrationTestCase):
	def test_public_files_are_linked_directly(self):
		url = whatsapp_media.get_public_media_url("/files/photo.jpg")
		self.assertTrue(url.endswith("/files/photo.jpg"))

	def test_private_file_token_resolves_to_the_file(self):
		file_doc = frappe.get_doc(
			{"doctype": "File", "file_name": "wa-test.txt", "content": b"hello", "is_private": 1}
		).insert(ignore_permissions=True)
		self.addCleanup(file_doc.delete, ignore_permissions=True)

		url = whatsapp_media.get_public_media_url(file_doc.file_url)
		token = url.split("token=")[1]

		self.assertEqual(whatsapp_media.get_file_for_media_token(token).name, file_doc.name)
		self.assertIsNone(whatsapp_media.get_file_for_media_token("not-a-token"))


class TestEventNotifications(IntegrationTestCase):
	def test_invoice_message_goes_to_the_customer_id(self):
		# SimpleNamespace, since a frappe._dict's `items` is the dict method
		doc = SimpleNamespace(
			name="ACC-SINV-0001",
			customer="CUST-0001",
			items=[frappe._dict(sales_order=None), frappe._dict(sales_order="TKT-0001")],
		)
		with (
			patch.object(sales_invoice.frappe.db, "get_value", return_value="Ann Lee"),
			patch.object(sales_invoice, "get_template_id", return_value="HXINV"),
			patch.object(sales_invoice, "get_document_pdf_link", return_value="https://x/pdf"),
			patch.object(sales_invoice, "enqueue_outbound_sales_order_whatsapp_template") as enqueue,
			patch.object(sales_invoice, "post_ticket_system_message") as note,
		):
			sales_invoice._send_invoice_message(doc)

		args = enqueue.call_args.args
		self.assertEqual(args[0], "TKT-0001")
		self.assertEqual(args[1], "CUST-0001")
		self.assertEqual(args[4]["customer_name"], "Ann Lee")
		self.assertEqual(args[3], "HXINV")
		self.assertEqual(args[4]["invoice_download_link"], "https://x/pdf")
		self.assertIn("Ann Lee (Customer)", note.call_args.args[1])

	def test_invoice_message_is_skipped_without_a_template(self):
		doc = SimpleNamespace(
			name="ACC-SINV-0001", customer="CUST-0001", items=[frappe._dict(sales_order="TKT-0001")]
		)
		with (
			patch.object(sales_invoice, "get_template_id", return_value="") as get_template_id,
			patch.object(sales_invoice, "enqueue_outbound_sales_order_whatsapp_template") as enqueue,
			patch.object(sales_invoice, "post_ticket_system_message") as note,
		):
			sales_invoice._send_invoice_message(doc)

		get_template_id.assert_called_once()
		self.assertFalse(enqueue.called)
		self.assertFalse(note.called)

	def test_accepted_message_names_the_latest_technician_and_is_per_technician(self):
		doc = frappe._dict(name="TKT-0001")

		def get_value(doctype, name, field=None, *args, **kwargs):
			if doctype == "Sales Order":
				return '["old@example.com", "new@example.com"]'
			return "New Tech"

		with (
			patch.object(sales_order.frappe.db, "get_value", side_effect=get_value),
			patch.object(sales_order, "_enqueue_template_to_parties") as enqueue,
		):
			sales_order.handle_accepted(doc)

		kwargs = enqueue.call_args.kwargs
		self.assertEqual(kwargs["content_variables"]["technician_name"], "New Tech")
		self.assertTrue(kwargs["message_id"].endswith("new@example.com"))

	def test_template_notification_posts_a_system_note_naming_recipients(self):
		doc = frappe._dict(
			name="TKT-0001",
			customer="CUST-A",
			custom_other_linked_customers=[frappe._dict(link="RLT-1")],
		)
		names = {("Customer", "CUST-A"): "Ann Lee", ("Realtor", "RLT-1"): "Jane Doe"}
		with (
			patch.object(sales_order, "_get_party_name", side_effect=lambda dt, name: names[(dt, name)]),
			patch.object(sales_order, "enqueue_outbound_sales_order_whatsapp_template") as enqueue,
			patch.object(sales_order, "post_ticket_system_message") as note,
		):
			sales_order._send_template_to_parties(doc, "HX1", "MID", {}, event_label="Ticket completed")

		self.assertEqual(
			[(c.kwargs["party_doctype"], c.args[1]) for c in enqueue.call_args_list],
			[("Customer", "CUST-A"), ("Realtor", "RLT-1")],
		)
		self.assertEqual(enqueue.call_args.kwargs["content_variables"]["customer_name"], "Jane Doe")
		text = note.call_args.args[1]
		self.assertIn("Ticket completed", text)
		self.assertIn("Ann Lee (Customer), Jane Doe (Realtor)", text)
