from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import api, messaging
from spectrum_ps.spectrum_ps.doc_events import raven_message, sales_order


def make_sales_order(name="TKT-0001", customer="CUST-A", realtors=(), **extra):
	return frappe._dict(
		name=name,
		customer=customer,
		custom_other_linked_customers=[frappe._dict(link=realtor) for realtor in realtors],
		**extra,
	)


def make_customer(name, active_sales_order=None):
	return SimpleNamespace(name=name, custom_active_sales_order=active_sales_order)


class TestSalesOrderParties(IntegrationTestCase):
	def test_realtors_are_deduplicated_and_exclude_the_customer(self):
		so = make_sales_order(realtors=["REALTOR-1", None, "CUST-A", "REALTOR-2", "REALTOR-1", ""])

		self.assertEqual(messaging.get_sales_order_realtors(so), ["REALTOR-1", "REALTOR-2"])

	def test_parties_are_the_customer_then_realtors(self):
		so = make_sales_order(realtors=["REALTOR-1"])

		self.assertEqual(messaging.get_sales_order_parties(so), ["CUST-A", "REALTOR-1"])

	def test_parties_without_customer(self):
		so = make_sales_order(customer=None, realtors=["REALTOR-1"])

		self.assertEqual(messaging.get_sales_order_parties(so), ["REALTOR-1"])


class TestActiveSalesOrderForRealtor(IntegrationTestCase):
	def test_valid_active_sales_order_is_used(self):
		realtor = make_customer("REALTOR-1", "TKT-0002")
		active = frappe._dict(name="TKT-0002", custom_raven_channel="CH-2")

		with (
			patch.object(messaging.frappe.db, "get_value", return_value=active),
			patch.object(messaging, "is_sales_order_party", return_value=True) as is_party,
			patch.object(messaging, "get_party_sales_order_names") as party_orders,
		):
			result = messaging.get_active_sales_order_for_customer(realtor)

		self.assertEqual(result, active)
		is_party.assert_called_once_with("REALTOR-1", "TKT-0002")
		party_orders.assert_not_called()

	def test_falls_back_to_latest_order_the_realtor_is_on(self):
		realtor = make_customer("REALTOR-1", None)
		latest = frappe._dict(name="TKT-0003", custom_raven_channel="CH-3")

		with (
			patch.object(
				messaging, "get_party_sales_order_names", return_value=["TKT-0001", "TKT-0003"]
			) as party_orders,
			patch.object(messaging.frappe, "get_all", return_value=[latest]) as get_all,
			patch.object(messaging, "set_active_sales_order") as set_active,
		):
			result = messaging.get_active_sales_order_for_customer(realtor)

		self.assertEqual(result, latest)
		party_orders.assert_called_once_with("REALTOR-1")
		self.assertEqual(get_all.call_args.kwargs["filters"]["name"], ["in", ["TKT-0001", "TKT-0003"]])
		set_active.assert_called_once_with(realtor, "TKT-0003")

	def test_active_order_they_are_no_longer_on_is_replaced(self):
		realtor = make_customer("REALTOR-1", "TKT-0002")
		stale = frappe._dict(name="TKT-0002", custom_raven_channel="CH-2")
		latest = frappe._dict(name="TKT-0004", custom_raven_channel="CH-4")

		with (
			patch.object(messaging.frappe.db, "get_value", return_value=stale),
			patch.object(messaging, "is_sales_order_party", return_value=False),
			patch.object(messaging, "get_party_sales_order_names", return_value=["TKT-0004"]),
			patch.object(messaging.frappe, "get_all", return_value=[latest]),
			patch.object(messaging, "set_active_sales_order") as set_active,
		):
			result = messaging.get_active_sales_order_for_customer(realtor)

		self.assertEqual(result, latest)
		set_active.assert_called_once_with(realtor, "TKT-0004")

	def test_no_orders_clears_active_order(self):
		realtor = make_customer("REALTOR-1", "TKT-0002")

		with (
			patch.object(messaging.frappe.db, "get_value", return_value=None),
			patch.object(messaging, "get_party_sales_order_names", return_value=[]),
			patch.object(messaging, "set_active_sales_order") as set_active,
		):
			result = messaging.get_active_sales_order_for_customer(realtor)

		self.assertIsNone(result)
		set_active.assert_called_once_with(realtor, None)


class TestOutboundToRealtors(IntegrationTestCase):
	def test_staff_message_goes_to_customer_and_each_realtor(self):
		doc = frappe._dict(
			name="MSG-1", channel_id="CH-1", owner="agent@example.com", text="<p>On my way</p>"
		)
		so = frappe._dict(name="TKT-0001", customer="CUST-A")
		customer = make_customer("CUST-A", "TKT-0001")
		realtor_here = make_customer("REALTOR-1", "TKT-0001")
		realtor_elsewhere = make_customer("REALTOR-2", "TKT-0009")
		agent = SimpleNamespace(first_name="Sam ", full_name="Sam Agent", name="agent@example.com")

		with (
			patch.object(
				raven_message,
				"_get_sales_order_and_recipients",
				return_value=(so, customer, [realtor_here, realtor_elsewhere]),
			),
			patch.object(raven_message.frappe, "get_doc", return_value=agent),
			patch.object(raven_message, "set_active_sales_order") as set_active,
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			raven_message.send_outbound_whatsapp(doc)

		set_active.assert_called_once_with(realtor_elsewhere, "TKT-0001")
		self.assertEqual(
			[c.kwargs["customer"] for c in enqueue.call_args_list], ["CUST-A", "REALTOR-1", "REALTOR-2"]
		)
		first = enqueue.call_args_list[0].kwargs
		self.assertEqual(first["body"], "*Sam*:\nOn my way")
		# Template variables must be JSON-serialisable for the Twilio template fallback
		self.assertEqual(first["template"]["content_variables"]["agent_name"], "Sam")

	def test_whatsapp_dedup_key_is_per_recipient(self):
		cache = {}
		with (
			patch.object(raven_message.frappe.cache, "get_value", side_effect=cache.get),
			patch.object(
				raven_message.frappe.cache,
				"set_value",
				side_effect=lambda key, value, **kwargs: cache.__setitem__(key, value),
			),
			patch.object(raven_message.frappe.db, "get_value", return_value="+15550001111"),
			patch.object(raven_message, "send_whatsapp_message", return_value="SM1") as send,
		):
			raven_message.deliver_to_whatsapp("MSG-1", "TKT-0001", "CUST-A", body="hi")
			raven_message.deliver_to_whatsapp("MSG-1", "TKT-0001", "REALTOR-1", body="hi")
			raven_message.deliver_to_whatsapp("MSG-1", "TKT-0001", "REALTOR-1", body="hi")

		self.assertEqual(send.call_count, 2)


class TestRealtorChannelSync(IntegrationTestCase):
	def test_added_and_removed_realtors_update_channel(self):
		before = make_sales_order(realtors=["REALTOR-OLD", "REALTOR-KEPT"])
		doc = MagicMock()
		doc.name = "TKT-0001"
		doc.docstatus = 0
		doc.get_doc_before_save.return_value = before
		doc.get.side_effect = make_sales_order(
			realtors=["REALTOR-KEPT", "REALTOR-NEW"],
			custom_raven_channel="CH-1",
			custom_ticket_status="New",
		).get
		new_realtor = make_customer("REALTOR-NEW", None)
		old_realtor = make_customer("REALTOR-OLD", "TKT-0001")

		def get_doc(doctype, name):
			return {"REALTOR-NEW": new_realtor, "REALTOR-OLD": old_realtor}[name]

		with (
			patch.object(sales_order.frappe.db, "exists", return_value=True),
			patch.object(sales_order.frappe.db, "get_value", return_value="TKT-0001"),
			patch.object(sales_order.frappe, "get_doc", side_effect=get_doc),
			patch.object(sales_order, "add_customer_bot_to_channel") as add_bot,
			patch.object(sales_order, "remove_customer_bot_from_channel") as remove_bot,
			patch.object(sales_order, "set_active_sales_order") as set_active,
		):
			sales_order.sync_sales_order_realtors(doc)

		add_bot.assert_called_once_with(new_realtor, "CH-1")
		remove_bot.assert_called_once_with("REALTOR-OLD", "CH-1")
		set_active.assert_has_calls([call(new_realtor, "TKT-0001"), call(old_realtor, None)])

	def test_new_sales_order_is_skipped(self):
		doc = MagicMock()
		doc.get_doc_before_save.return_value = None

		with patch.object(sales_order, "add_customer_bot_to_channel") as add_bot:
			sales_order.sync_sales_order_realtors(doc)

		add_bot.assert_not_called()


class TestCreateSalesOrderRealtors(IntegrationTestCase):
	def test_realtor_argument_forms(self):
		self.assertEqual(api._parse_realtor("CUST-R"), "CUST-R")
		self.assertEqual(api._parse_realtor('["CUST-R"]'), ["CUST-R"])
		self.assertEqual(api._parse_realtor('{"phone": "+1 5550001111"}'), {"phone": "+1 5550001111"})

	def test_realtor_rows_are_deduplicated_and_skip_the_customer(self):
		with patch.object(api.frappe.db, "exists", return_value=True):
			rows = api._get_realtor_rows(["CUST-R", "CUST-A", "CUST-R", "CUST-S"], "CUST-A")

		self.assertEqual(rows, [{"link": "CUST-R"}, {"link": "CUST-S"}])

	def test_existing_realtor_is_found_by_phone(self):
		details = {"phone": "+1 555-000-1111", "customer_name": "Riley Realtor"}

		with (
			patch.object(api, "_find_customer_by_phone", return_value="CUST-R") as find,
			patch.object(api, "_create_customer_with_contact") as create,
		):
			row = api._get_or_create_realtor(details)

		find.assert_called_once_with("+15550001111", "+1 555-000-1111")
		create.assert_not_called()
		self.assertEqual(row["link"], "CUST-R")
		self.assertEqual(frappe.parse_json(row["realtor_information"]), details)

	def test_new_realtor_is_created(self):
		details = {"phone": "+1 555-000-2222", "customer_name": "New Realtor"}

		with (
			patch.object(api, "_find_customer_by_phone", return_value=None),
			patch.object(api, "_create_customer_with_contact", return_value="CUST-NEW") as create,
		):
			row = api._get_or_create_realtor(details)

		create.assert_called_once_with(
			{
				"customer_name": "New Realtor",
				"phone": "+1 555-000-2222",
				"email_id": None,
				"customer_type": None,
			},
			"+15550002222",
		)
		self.assertEqual(row["link"], "CUST-NEW")

	def test_fastapi_realtor_shape_is_accepted(self):
		details = {"realtorName": "Riley", "realtorCell": "+1 555-000-3333", "realtorEmail": "r@example.com"}

		with (
			patch.object(api, "_find_customer_by_phone", return_value=None),
			patch.object(api, "_create_customer_with_contact", return_value="CUST-RILEY") as create,
		):
			row = api._get_or_create_realtor(details)

		create.assert_called_once_with(
			{
				"customer_name": "Riley",
				"phone": "+1 555-000-3333",
				"email_id": "r@example.com",
				"customer_type": None,
			},
			"+15550003333",
		)
		self.assertEqual(row["link"], "CUST-RILEY")
		self.assertEqual(frappe.parse_json(row["realtor_information"]), details)

	def test_invalid_realtor_phone_is_a_validation_error(self):
		with self.assertRaises(frappe.ValidationError):
			api._get_or_create_realtor({"realtorName": "Riley", "realtorCell": "abc"})

	def test_unknown_realtor_name_is_rejected(self):
		with (
			patch.object(api.frappe.db, "exists", return_value=False),
			self.assertRaises(frappe.ValidationError),
		):
			api._get_or_create_realtor("NOPE")


class TestCreateCustomer(IntegrationTestCase):
	def _create(self, details, primary_contact):
		inserted = []

		def get_doc(data):
			inserted.append(data)
			doc = MagicMock()
			doc.insert.return_value = doc
			doc.name = "CUST-NEW"
			return doc

		with (
			patch.object(api.frappe, "get_doc", side_effect=get_doc),
			patch.object(api.frappe.db, "get_value", return_value=primary_contact),
		):
			name = api._create_customer_with_contact(details, "+15550004444")

		self.assertEqual(name, "CUST-NEW")
		return inserted

	def test_only_known_customer_fields_are_set(self):
		inserted = self._create(
			{
				"customer_name": "Casey",
				"phone": "+1 555 000 4444",
				"email_id": "c@example.com",
				"salutation": "Mr",
				"customer_group": "Commercial",
			},
			primary_contact="CONTACT-1",
		)

		self.assertEqual(
			inserted,
			[
				{
					"doctype": "Customer",
					"customer_name": "Casey",
					"email_id": "c@example.com",
					"mobile_no": "+15550004444",
				}
			],
		)

	def test_name_falls_back_to_first_and_last_name(self):
		inserted = self._create(
			{"customer_name": "", "first_name": "Casey", "last_name": "Jones"}, primary_contact="C-1"
		)

		self.assertEqual(inserted[0]["customer_name"], "Casey Jones")

	def test_contact_is_created_only_when_erpnext_did_not(self):
		inserted = self._create({"customer_name": "Casey"}, primary_contact=None)

		self.assertEqual([doc["doctype"] for doc in inserted], ["Customer", "Contact"])
		self.assertEqual(inserted[1]["links"], [{"link_doctype": "Customer", "link_name": "CUST-NEW"}])
