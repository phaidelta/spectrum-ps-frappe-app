from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import api, customer_bot, messaging
from spectrum_ps.exceptions import NoActiveSalesOrdersException
from spectrum_ps.spectrum_ps.doc_events import raven_message, sales_order


def make_sales_order(name="TKT-0001", customer="CUST-A", realtors=(), **extra):
	return frappe._dict(
		name=name,
		customer=customer,
		custom_other_linked_customers=[
			frappe._dict(link=realtor[0], email_id=realtor[1])
			if isinstance(realtor, tuple)
			else frappe._dict(link=realtor)
			for realtor in realtors
		],
		**extra,
	)


def make_customer(name, active_sales_order=None):
	return frappe._dict(doctype="Customer", name=name, custom_active_sales_order=active_sales_order)


def make_realtor(name, active_sales_order=None):
	return frappe._dict(doctype="Realtor", name=name, active_sales_order=active_sales_order)


class TestSalesOrderParties(IntegrationTestCase):
	def test_realtors_are_deduplicated(self):
		so = make_sales_order(realtors=["RLT-1", None, "RLT-2", "RLT-1", ""])

		self.assertEqual(messaging.get_sales_order_realtors(so), ["RLT-1", "RLT-2"])

	def test_parties_are_the_customer_then_realtors_with_their_doctype(self):
		so = make_sales_order(realtors=["RLT-1"])

		self.assertEqual(
			messaging.get_sales_order_parties(so), [("Customer", "CUST-A"), ("Realtor", "RLT-1")]
		)

	def test_parties_without_customer(self):
		so = make_sales_order(customer=None, realtors=["RLT-1"])

		self.assertEqual(messaging.get_sales_order_parties(so), [("Realtor", "RLT-1")])

	def test_realtor_emails_come_from_the_sales_order_rows(self):
		so = make_sales_order(realtors=[("RLT-1", "this-order@example.com"), ("RLT-2", None)])

		self.assertEqual(messaging.get_sales_order_realtor_emails(so), {"RLT-1": "this-order@example.com"})

	def test_party_fields_differ_per_doctype(self):
		self.assertEqual(messaging.get_party_active_sales_order(make_realtor("RLT-1", "TKT-1")), "TKT-1")
		self.assertEqual(messaging.get_party_active_sales_order(make_customer("CUST-A", "TKT-2")), "TKT-2")
		self.assertEqual(
			messaging.get_party_display_name(
				frappe._dict(doctype="Realtor", name="RLT-1", realtor_name="Jane ")
			),
			"Jane",
		)

	def test_set_active_sales_order_uses_the_realtor_field(self):
		realtor = MagicMock()
		realtor.doctype = "Realtor"
		realtor.get.return_value = None

		messaging.set_active_sales_order(realtor, "TKT-0001")

		realtor.get.assert_called_once_with("active_sales_order")
		self.assertEqual(realtor.active_sales_order, "TKT-0001")
		realtor.save.assert_called_once_with(ignore_permissions=True)


class TestWhatsAppSenderLookup(IntegrationTestCase):
	def test_customer_and_realtor_with_the_number_are_both_found(self):
		def get_value(doctype, filters, field):
			return {"Customer": "CUST-A", "Realtor": "RLT-1"}[doctype]

		with (
			patch.object(messaging.frappe.db, "get_value", side_effect=get_value),
			patch.object(messaging.frappe, "get_doc", side_effect=lambda dt, name: (dt, name)),
		):
			parties = messaging.get_parties_by_whatsapp("whatsapp:+15550001111")

		self.assertEqual(parties, [("Customer", "CUST-A"), ("Realtor", "RLT-1")])

	def test_unknown_number_raises(self):
		with (
			patch.object(messaging.frappe.db, "get_value", return_value=None),
			self.assertRaises(messaging.NonExistentCustomerError),
		):
			messaging.get_parties_by_whatsapp("+15550001111")

	def test_first_party_with_an_active_order_wins(self):
		customer = make_customer("CUST-A")
		realtor = make_realtor("RLT-1")
		active = frappe._dict(name="TKT-0002", custom_raven_channel="CH-2")

		with (
			patch.object(customer_bot, "get_parties_by_whatsapp", return_value=[customer, realtor]),
			patch.object(
				customer_bot, "get_active_sales_order_for_party", side_effect=[None, active]
			) as get_active,
		):
			result = customer_bot.get_raven_channel_and_sales_order("+15550001111")

		self.assertEqual(result, ("CH-2", "TKT-0002", realtor))
		self.assertEqual(get_active.call_count, 2)

	def test_no_active_order_for_anyone_raises(self):
		customer = make_customer("CUST-A")

		with (
			patch.object(customer_bot, "get_parties_by_whatsapp", return_value=[customer]),
			patch.object(customer_bot, "get_active_sales_order_for_party", return_value=None),
			self.assertRaises(NoActiveSalesOrdersException),
		):
			customer_bot.get_raven_channel_and_sales_order("+15550001111")


class TestActiveSalesOrderForRealtor(IntegrationTestCase):
	def test_valid_active_sales_order_is_used(self):
		realtor = make_realtor("RLT-1", "TKT-0002")
		active = frappe._dict(name="TKT-0002", custom_raven_channel="CH-2")

		with (
			patch.object(messaging.frappe.db, "get_value", return_value=active),
			patch.object(messaging, "is_sales_order_party", return_value=True) as is_party,
			patch.object(messaging, "get_party_sales_order_names") as party_orders,
		):
			result = messaging.get_active_sales_order_for_party(realtor)

		self.assertEqual(result, active)
		is_party.assert_called_once_with("Realtor", "RLT-1", "TKT-0002")
		party_orders.assert_not_called()

	def test_falls_back_to_latest_order_the_realtor_is_on(self):
		realtor = make_realtor("RLT-1", None)
		latest = frappe._dict(name="TKT-0003", custom_raven_channel="CH-3")

		with (
			patch.object(
				messaging, "get_party_sales_order_names", return_value=["TKT-0001", "TKT-0003"]
			) as party_orders,
			patch.object(messaging.frappe, "get_all", return_value=[latest]) as get_all,
			patch.object(messaging, "set_active_sales_order") as set_active,
		):
			result = messaging.get_active_sales_order_for_party(realtor)

		self.assertEqual(result, latest)
		party_orders.assert_called_once_with("Realtor", "RLT-1")
		self.assertEqual(get_all.call_args.kwargs["filters"]["name"], ["in", ["TKT-0001", "TKT-0003"]])
		set_active.assert_called_once_with(realtor, "TKT-0003")

	def test_active_order_they_are_no_longer_on_is_replaced(self):
		realtor = make_realtor("RLT-1", "TKT-0002")
		stale = frappe._dict(name="TKT-0002", custom_raven_channel="CH-2")
		latest = frappe._dict(name="TKT-0004", custom_raven_channel="CH-4")

		with (
			patch.object(messaging.frappe.db, "get_value", return_value=stale),
			patch.object(messaging, "is_sales_order_party", return_value=False),
			patch.object(messaging, "get_party_sales_order_names", return_value=["TKT-0004"]),
			patch.object(messaging.frappe, "get_all", return_value=[latest]),
			patch.object(messaging, "set_active_sales_order") as set_active,
		):
			result = messaging.get_active_sales_order_for_party(realtor)

		self.assertEqual(result, latest)
		set_active.assert_called_once_with(realtor, "TKT-0004")

	def test_no_orders_clears_active_order(self):
		realtor = make_realtor("RLT-1", "TKT-0002")

		with (
			patch.object(messaging.frappe.db, "get_value", return_value=None),
			patch.object(messaging, "get_party_sales_order_names", return_value=[]),
			patch.object(messaging, "set_active_sales_order") as set_active,
		):
			result = messaging.get_active_sales_order_for_party(realtor)

		self.assertIsNone(result)
		set_active.assert_called_once_with(realtor, None)

	def test_customer_orders_are_looked_up_by_customer_and_realtor_orders_by_row(self):
		with patch.object(messaging.frappe, "get_all", return_value=["TKT-1", "TKT-1"]) as get_all:
			self.assertEqual(messaging.get_party_sales_order_names("Customer", "CUST-A"), ["TKT-1", "TKT-1"])
			self.assertEqual(get_all.call_args.args[0], "Sales Order")

			self.assertEqual(messaging.get_party_sales_order_names("Realtor", "RLT-1"), ["TKT-1"])
			self.assertEqual(get_all.call_args.args[0], "Sales Order Linked Customers")
			self.assertEqual(get_all.call_args.kwargs["filters"]["link"], "RLT-1")


class TestOutboundToRealtors(IntegrationTestCase):
	def test_staff_message_goes_to_customer_and_each_realtor(self):
		doc = frappe._dict(
			name="MSG-1", channel_id="CH-1", owner="agent@example.com", text="<p>On my way</p>"
		)
		so = frappe._dict(name="TKT-0001", customer="CUST-A")
		customer = make_customer("CUST-A", "TKT-0001")
		realtor_here = make_realtor("RLT-1", "TKT-0001")
		realtor_elsewhere = make_realtor("RLT-2", "TKT-0009")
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
			[(c.kwargs["party_doctype"], c.kwargs["customer"]) for c in enqueue.call_args_list],
			[("Customer", "CUST-A"), ("Realtor", "RLT-1"), ("Realtor", "RLT-2")],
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
			patch.object(raven_message.frappe.db, "get_value", return_value="+15550001111") as get_value,
			patch.object(raven_message, "send_whatsapp_message", return_value="SM1") as send,
			patch.object(raven_message, "record_outbound_message"),
		):
			raven_message.deliver_to_whatsapp("MSG-1", "TKT-0001", "CUST-A", body="hi")
			raven_message.deliver_to_whatsapp(
				"MSG-1", "TKT-0001", "CUST-A", body="hi", party_doctype="Realtor"
			)
			raven_message.deliver_to_whatsapp(
				"MSG-1", "TKT-0001", "RLT-1", body="hi", party_doctype="Realtor"
			)
			raven_message.deliver_to_whatsapp(
				"MSG-1", "TKT-0001", "RLT-1", body="hi", party_doctype="Realtor"
			)

		self.assertEqual(send.call_count, 3)
		self.assertEqual(get_value.call_args.args[:3], ("Realtor", "RLT-1", "mobile_no"))


class TestRealtorChannelSync(IntegrationTestCase):
	def test_added_and_removed_realtors_update_channel(self):
		before = make_sales_order(realtors=["RLT-OLD", "RLT-KEPT"])
		doc = MagicMock()
		doc.name = "TKT-0001"
		doc.docstatus = 0
		doc.get_doc_before_save.return_value = before
		doc.get.side_effect = make_sales_order(
			realtors=["RLT-KEPT", "RLT-NEW"],
			custom_raven_channel="CH-1",
			custom_ticket_status="New",
		).get
		new_realtor = make_realtor("RLT-NEW", None)
		old_realtor = make_realtor("RLT-OLD", "TKT-0001")

		def get_doc(doctype, name):
			self.assertEqual(doctype, "Realtor")
			return {"RLT-NEW": new_realtor, "RLT-OLD": old_realtor}[name]

		with (
			patch.object(sales_order.frappe.db, "exists", return_value=True),
			patch.object(sales_order.frappe.db, "get_value", return_value="TKT-0001"),
			patch.object(sales_order.frappe, "get_doc", side_effect=get_doc),
			patch.object(sales_order, "add_party_bot_to_channel") as add_bot,
			patch.object(sales_order, "remove_party_bot_from_channel") as remove_bot,
			patch.object(sales_order, "set_active_sales_order") as set_active,
		):
			sales_order.sync_sales_order_realtors(doc)

		add_bot.assert_called_once_with(new_realtor, "CH-1")
		remove_bot.assert_called_once_with("Realtor", "RLT-OLD", "CH-1")
		set_active.assert_has_calls([call(new_realtor, "TKT-0001"), call(old_realtor, None)])

	def test_new_sales_order_is_skipped(self):
		doc = MagicMock()
		doc.get_doc_before_save.return_value = None

		with patch.object(sales_order, "add_party_bot_to_channel") as add_bot:
			sales_order.sync_sales_order_realtors(doc)

		add_bot.assert_not_called()

	def test_realtor_without_bot_gets_one(self):
		realtor = MagicMock()
		realtor.doctype = "Realtor"
		realtor.get.return_value = None
		realtor.ensure_raven_bot.return_value = "RLT-1"

		self.assertEqual(sales_order.ensure_party_has_bot(realtor), "RLT-1")
		realtor.ensure_raven_bot.assert_called_once_with()


class TestCreateSalesOrderRealtors(IntegrationTestCase):
	def test_realtor_argument_forms(self):
		self.assertEqual(api._parse_realtor("RLT-00001"), "RLT-00001")
		self.assertEqual(api._parse_realtor('["RLT-00001"]'), ["RLT-00001"])
		self.assertEqual(api._parse_realtor('{"phone": "+1 5550001111"}'), {"phone": "+1 5550001111"})

	def test_realtor_rows_are_deduplicated(self):
		with patch.object(api.frappe.db, "exists", return_value=True):
			rows = api._get_realtor_rows(["RLT-1", "RLT-1", "RLT-2"])

		self.assertEqual(rows, [{"link": "RLT-1"}, {"link": "RLT-2"}])

	def _existing(self, details, add_email_result):
		realtor_doc = MagicMock()
		realtor_doc.name = "RLT-1"
		realtor_doc.email_id = "default@example.com"
		realtor_doc.add_email.return_value = add_email_result

		with (
			patch.object(api, "_find_realtor_by_phone", return_value="RLT-1") as find,
			patch.object(api.frappe, "get_doc", return_value=realtor_doc),
		):
			row = api._get_or_create_realtor(details)

		return row, realtor_doc, find

	def test_existing_realtor_is_found_by_phone_and_a_new_email_is_remembered(self):
		details = {
			"realtorName": "Riley",
			"realtorCell": "+1 555-000-1111",
			"realtorEmail": "new@example.com",
		}

		row, realtor_doc, find = self._existing(details, add_email_result=True)

		find.assert_called_once_with("+15550001111", "+1 555-000-1111")
		realtor_doc.add_email.assert_called_once_with("new@example.com")
		realtor_doc.save.assert_called_once_with(ignore_permissions=True)
		# Communication about this order uses the email given for it, not the realtor's default
		self.assertEqual(row["link"], "RLT-1")
		self.assertEqual(row["email_id"], "new@example.com")
		self.assertEqual(frappe.parse_json(row["realtor_information"]), details)

	def test_existing_realtor_without_an_email_uses_their_default(self):
		row, realtor_doc, _ = self._existing({"phone": "+15550001111"}, add_email_result=False)

		realtor_doc.save.assert_not_called()
		self.assertEqual(row["email_id"], "default@example.com")

	def test_new_realtor_is_created(self):
		details = {
			"realtorName": " Riley ",
			"realtorCell": "+1 555-000-3333",
			"realtorEmail": "r@example.com",
		}
		inserted = []

		def get_doc(data):
			inserted.append(data)
			doc = MagicMock()
			doc.insert.return_value = doc
			doc.name = "RLT-NEW"
			doc.email_id = data["email_id"]
			return doc

		with (
			patch.object(api, "_find_realtor_by_phone", return_value=None),
			patch.object(api.frappe, "get_doc", side_effect=get_doc),
		):
			row = api._get_or_create_realtor(details)

		self.assertEqual(
			inserted,
			[
				{
					"doctype": "Realtor",
					"realtor_name": "Riley",
					"mobile_no": "+15550003333",
					"email_id": "r@example.com",
				}
			],
		)
		self.assertEqual(row["link"], "RLT-NEW")
		self.assertEqual(row["email_id"], "r@example.com")

	def test_realtor_keys_are_accepted(self):
		details = api._realtor_details(
			{"realtor_name": "Riley", "mobile_no": "+15550001111", "email_id": "r@example.com"}
		)
		self.assertEqual(
			details, {"realtor_name": "Riley", "phone": "+15550001111", "email_id": "r@example.com"}
		)

	def test_new_realtor_needs_a_name(self):
		with (
			patch.object(api, "_find_realtor_by_phone", return_value=None),
			self.assertRaises(frappe.ValidationError),
		):
			api._get_or_create_realtor({"realtorCell": "+15550001111"})

	def test_invalid_realtor_phone_is_a_validation_error(self):
		with self.assertRaises(frappe.ValidationError):
			api._get_or_create_realtor({"realtorName": "Riley", "realtorCell": "abc"})

	def test_get_or_create_realtor_needs_create_permission(self):
		with (
			patch.object(api.frappe, "has_permission", return_value=False),
			patch.object(api, "_get_or_create_realtor") as get_or_create,
			self.assertRaises(frappe.PermissionError),
		):
			api.get_or_create_realtor('{"realtorCell": "+15550001111"}')

		get_or_create.assert_not_called()

	def test_get_or_create_realtor_parses_the_details(self):
		with (
			patch.object(api.frappe, "has_permission", return_value=True),
			patch.object(api, "_get_or_create_realtor", return_value={"link": "RLT-1"}) as get_or_create,
		):
			self.assertEqual(api.get_or_create_realtor('{"realtorCell": "+15550001111"}'), {"link": "RLT-1"})

		get_or_create.assert_called_once_with({"realtorCell": "+15550001111"})

	def test_unknown_realtor_id_is_rejected(self):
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
