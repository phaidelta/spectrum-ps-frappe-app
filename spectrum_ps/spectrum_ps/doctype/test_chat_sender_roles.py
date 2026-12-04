from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import whatsapp_context
from spectrum_ps.chat import sender_roles
from spectrum_ps.spectrum_ps.doc_events import raven_message

BOTH = "both@x.com"
TECH = "tech@x.com"
ADMIN = "admin@x.com"
STAFF = "staff@x.com"


def fake_get_all(technicians, administrators, assignees, records=None):
	"""frappe.get_all for Has Role, Technician and ToDo, recording the ToDo queries.

	`technicians` have the Technician role; `records` have a Technician record (all technicians by default).
	"""
	calls = []
	records = technicians if records is None else records

	def get_all(doctype, filters=None, pluck=None, **kwargs):
		calls.append(doctype)
		if doctype == "Has Role":
			holders = technicians if filters["role"] == "Technician" else administrators
			return [user for user in holders if user in filters["parent"][1]]
		if doctype == "Technician":
			return [user for user in records if user in filters["user"][1]]
		if doctype == "ToDo":
			return list(assignees)
		raise AssertionError(doctype)

	return get_all, calls


class TestChatSenderRoles(IntegrationTestCase):
	def roles(self, users, ticket, assignees=()):
		get_all, calls = fake_get_all([BOTH, TECH], [BOTH, ADMIN], assignees)
		with patch.object(sender_roles.frappe, "get_all", side_effect=get_all):
			return sender_roles.staff_roles(users, ticket), calls

	def test_single_roles(self):
		roles, calls = self.roles([TECH, ADMIN, STAFF], "SO-1")
		self.assertEqual(
			roles,
			{
				TECH: sender_roles.ROLE_TECHNICIAN,
				ADMIN: sender_roles.ROLE_ADMINISTRATOR,
				STAFF: sender_roles.ROLE_STAFF,
			},
		)
		# Nobody is both, so the ticket's assignments are not needed
		self.assertNotIn("ToDo", calls)

	def test_admin_and_technician_is_technician_only_when_assigned(self):
		roles, _ = self.roles([BOTH], "SO-1", assignees=[BOTH])
		self.assertEqual(roles[BOTH], sender_roles.ROLE_TECHNICIAN)

		roles, _ = self.roles([BOTH], "SO-1", assignees=[TECH])
		self.assertEqual(roles[BOTH], sender_roles.ROLE_ADMINISTRATOR)

	def test_admin_and_technician_without_a_ticket_is_administrator(self):
		roles, calls = self.roles([BOTH], None)
		self.assertEqual(roles[BOTH], sender_roles.ROLE_ADMINISTRATOR)
		self.assertNotIn("ToDo", calls)

	def test_technician_record_without_the_role_is_not_a_technician(self):
		# FORMER had the Technician role taken away; their Technician record stays for its details
		former = "former@x.com"
		get_all, _ = fake_get_all([TECH], [], (), records=[TECH, former])
		with patch.object(sender_roles.frappe, "get_all", side_effect=get_all):
			roles = sender_roles.staff_roles([TECH, former], "SO-1")
		self.assertEqual(roles, {TECH: sender_roles.ROLE_TECHNICIAN, former: sender_roles.ROLE_STAFF})

	def test_cancelled_assignments_do_not_count(self):
		with patch.object(sender_roles.frappe, "get_all", return_value=[]) as get_all:
			sender_roles.ticket_assignees("SO-1")
		self.assertEqual(get_all.call_args.kwargs["filters"]["status"], ["!=", "Cancelled"])

	def test_with_role(self):
		self.assertEqual(sender_roles.with_role(" Sam ", "Technician"), "Sam (Technician)")
		self.assertEqual(sender_roles.with_role("Sam", sender_roles.ROLE_STAFF), "Sam")
		self.assertEqual(sender_roles.with_role("Sam", None), "Sam")

	def test_get_sender_roles_hides_staff(self):
		with (
			patch.object(sender_roles.frappe, "has_permission", return_value=True),
			patch.object(sender_roles, "ticket_for_channel", return_value="SO-1"),
			patch.object(
				sender_roles,
				"staff_roles",
				return_value={BOTH: sender_roles.ROLE_TECHNICIAN, STAFF: sender_roles.ROLE_STAFF},
			) as staff_roles,
		):
			result = sender_roles.get_sender_roles("CH-1", f'["{BOTH}", "{STAFF}"]')
		self.assertEqual(result, {BOTH: "Technician", STAFF: None})
		staff_roles.assert_called_once_with([BOTH, STAFF], "SO-1")

	def test_whatsapp_staff_message_names_the_role(self):
		doc = frappe._dict(
			name="MSG-1", channel_id="CH-1", owner=BOTH, message_type="Text", text="<p>On my way</p>"
		)
		so = SimpleNamespace(name="SO-1")
		customer = SimpleNamespace(name="CUST-A", doctype="Customer")
		with (
			patch.object(raven_message, "_get_sales_order_and_recipients", return_value=(so, customer, [])),
			patch.object(
				raven_message.frappe,
				"get_doc",
				return_value=SimpleNamespace(first_name="Sam", full_name="Sam Both", name=BOTH),
			),
			patch.object(raven_message, "staff_role", return_value="Technician") as staff_role,
			patch.object(raven_message, "get_party_active_sales_order", return_value="SO-1"),
			patch.object(raven_message.frappe, "enqueue") as enqueue,
		):
			raven_message._forward_staff_message(doc)

		staff_role.assert_called_once_with(BOTH, "SO-1")
		self.assertEqual(enqueue.call_args.kwargs["body"], "*Sam (Technician)*:\nOn my way")
		self.assertEqual(
			enqueue.call_args.kwargs["template"]["content_variables"]["agent_name"], "Sam (Technician)"
		)

	def test_whatsapp_quote_of_a_staff_message_names_the_role(self):
		message = frappe._dict(
			text="Gate is open", message_type="Text", file=None, owner=ADMIN, bot=None, channel_id="CH-1"
		)

		def get_value(doctype, name, fields, as_dict=False):
			return message if doctype == "Raven Message" else {"first_name": "Adam"}

		with (
			patch.object(whatsapp_context.frappe.db, "get_value", side_effect=get_value),
			patch.object(whatsapp_context, "ticket_for_channel", return_value="SO-1"),
			patch.object(whatsapp_context, "staff_role", return_value="Administrator") as staff_role,
		):
			quote = whatsapp_context.whatsapp_quote_for_raven_message("RM-1")

		staff_role.assert_called_once_with(ADMIN, "SO-1")
		self.assertEqual(quote, "> Adam (Administrator): Gate is open")
