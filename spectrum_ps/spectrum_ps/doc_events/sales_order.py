import json

import frappe
from frappe import _
from frappe.desk.doctype.notification_log.notification_log import (
	enqueue_create_notification,
)

from spectrum_ps.chat.auto_members import (
	SKIPPED_DISABLED,
	SKIPPED_NO_RAVEN_USER,
	get_ticket_chat_auto_add_users,
)
from spectrum_ps.config import (
	TEMPLATE_ORDER_COMPLETE,
	TEMPLATE_ORDER_GREETINGS,
	TEMPLATE_REALTOR_ORDER_COMPLETE,
	TEMPLATE_REALTOR_ORDER_GREETINGS,
	TEMPLATE_REALTOR_TECHNICIAN_ASSIGNMENT_ACCEPTED,
	TEMPLATE_TECHNICIAN_ASSIGNMENT_ACCEPTED,
	get_template_id,
)
from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.config.logic_config import (
	CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES,
	INACTIVE_TICKET_STATUSES,
	KEEP_ACTIVE_TICKET_AS_ACTIVE_ON_NEW_TICKET,
	TECHNICIAN_INACTIVE_TICKET_STATES,
	TICKET_STATUS_CLOSED,
)
from spectrum_ps.context_managers import as_user
from spectrum_ps.logger import log_error
from spectrum_ps.messaging import (
	PARTY_DOCTYPES,
	REALTOR_DOCTYPE,
	get_active_sales_order_for_party,
	get_party_active_sales_order,
	get_party_raven_bot,
	get_party_role_label,
	get_sales_order_parties,
	get_sales_order_realtors,
	party_field,
	set_active_sales_order,
)
from spectrum_ps.spectrum_ps.doc_events.customer import create_customer_bot
from spectrum_ps.spectrum_ps.doc_events.todo import is_system_manager
from spectrum_ps.technicians import is_technician
from spectrum_ps.utils import enqueue_outbound_sales_order_whatsapp_template, post_ticket_system_message


def _get_party_name(party_doctype: str, party_name: str) -> str:
	"""A Customer's `customer_name` or a Realtor's `realtor_name`."""
	return (
		frappe.db.get_value(party_doctype, party_name, party_field(party_doctype, "display_name"))
		or party_name
	)


def _template_for_party(
	party_doctype: str, party: str, template_id: str, realtor_template_id: str | None, customer_name: str
) -> tuple[str, dict]:
	"""Which template a party gets, and the name variables it needs.

	The customer gets `template_id` with their own name as `customer_name`. A realtor gets
	`realtor_template_id`, worded for a realtor, with `realtor_name` (theirs) and `customer_name` (the
	order's customer). Until a realtor template is configured, a realtor gets the customer template with
	their own name as `customer_name`, as before.
	"""
	recipient_name = _get_party_name(party_doctype, party)
	if party_doctype == REALTOR_DOCTYPE and realtor_template_id:
		return realtor_template_id, {"realtor_name": recipient_name, "customer_name": customer_name}
	return template_id, {"customer_name": recipient_name}


def _enqueue_template_to_parties(
	doc,
	template: str,
	message_id: str,
	content_variables: dict,
	event_label: str | None = None,
	realtor_template: str | None = None,
):
	"""Queue a WhatsApp template to the Sales Order's customer and each linked realtor.

	`template` and `realtor_template` name the Spectrum PS Ticket Settings fields that hold the Twilio
	template IDs (see `get_template_id`); see `_send_template_to_parties` for the rest.
	"""
	context = f"Sales Order: {doc.name}"
	_send_template_to_parties(
		doc,
		get_template_id(template, context),
		message_id,
		content_variables,
		event_label=event_label,
		realtor_template_id=get_template_id(realtor_template, context) if realtor_template else None,
	)


def _send_template_to_parties(
	doc,
	template_id: str,
	message_id: str,
	content_variables: dict,
	event_label: str | None = None,
	realtor_template_id: str | None = None,
):
	"""Queue the WhatsApp template `template_id` (or `realtor_template_id` for a realtor) to each party.

	The name variables are filled in per recipient (see `_template_for_party`). A party whose template
	is not configured is skipped (`get_template_id` has logged it). With `event_label`, a System message
	in the ticket channel notes who is being sent that notification.
	"""
	parties = get_sales_order_parties(doc)
	customer_name = doc.get("customer_name") or (
		_get_party_name("Customer", doc.customer) if doc.get("customer") else ""
	)
	sent_to = []
	for party_doctype, party in parties:
		party_template_id, name_variables = _template_for_party(
			party_doctype, party, template_id, realtor_template_id, customer_name
		)
		if not party_template_id:
			continue
		enqueue_outbound_sales_order_whatsapp_template(
			doc.name,
			party,
			template_id=party_template_id,
			message_id=message_id,
			content_variables={**content_variables, **name_variables},
			party_doctype=party_doctype,
		)
		sent_to.append((party_doctype, party))

	if event_label and sent_to:
		post_whatsapp_notification_note(doc, event_label, sent_to)


def post_whatsapp_notification_note(doc, event_label: str, parties: list[tuple[str, str]]):
	"""System message in the ticket channel: which WhatsApp notification went to whom.

	`parties` are `(doctype, name)` pairs, as returned by `get_sales_order_parties`.
	"""
	recipients = ", ".join(
		"{0} ({1})".format(_get_party_name(party_doctype, party), get_party_role_label(party_doctype))
		for party_doctype, party in parties
	)
	post_ticket_system_message(
		doc.name,
		_('WhatsApp notification "{0}" sent to {1}.').format(event_label, recipients),
		event="whatsapp_notification",
	)


def handle_completed(doc):
	frappe.log(f"Sending Completion message to customer and realtors for {doc.name}..")

	_enqueue_template_to_parties(
		doc,
		template=TEMPLATE_ORDER_COMPLETE,
		realtor_template=TEMPLATE_REALTOR_ORDER_COMPLETE,
		message_id=f"{doc.name}-Sale-Order-Completion-Message",
		content_variables={"order_id": doc.name},
		event_label=_("Ticket completed"),
	)


def before_validate(doc):
	# nosemgrep: frappe-semgrep-rules.rules.frappe-no-functional-code
	doc.custom_ticket_type = json.dumps(
		list(map(lambda x: x.item_name, doc.items)) if isinstance(doc.items, list) else []
	)


def handle_assignment(doc):
	frappe.log("Sending Notification to send assigned Technician")
	technician = doc.flags.get("assigned_to")

	if not technician:
		assignees = frappe.parse_json(frappe.db.get_value("Sales Order", doc.name, "_assign") or "[]")
		technician = assignees[0] if assignees else None

	if not technician:
		frappe.log(f"Sales Order `{doc.name}` is Assigned but has no Assignee")
		return

	priority = doc.get("custom_priority") or "Medium"
	msg = f"Ticket {doc.name} has been assigned to you. Priority - {priority}"
	frappe.log(f"Sending Assignment notification for {doc.name} to {technician}")

	enqueue_create_notification(
		[technician],
		{
			"type": "Alert",
			"subject": msg,
			"document_type": "Sales Order",
			"document_name": doc.name,
			"from_user": frappe.session.user,
		},
	)


def handle_accepted(doc):
	assigness = frappe.parse_json(frappe.db.get_value("Sales Order", doc.name, "_assign") or "[]")
	if not assigness:
		frappe.log(f"Sales Order `{doc.name}` accepted but has no assignee; skipping customer message")
		return

	# The most recent assignee is the one accepting, e.g. after the first technician rejected
	technician = assigness[-1]
	technician_name = frappe.db.get_value("User", technician, "full_name") or technician

	frappe.log(f"Sending Technician-assigned message to customer and realtors for {doc.name}..")

	_enqueue_template_to_parties(
		doc,
		template=TEMPLATE_TECHNICIAN_ASSIGNMENT_ACCEPTED,
		realtor_template=TEMPLATE_REALTOR_TECHNICIAN_ASSIGNMENT_ACCEPTED,
		# Per technician, so a reassigned technician accepting is announced too
		message_id=f"{doc.name}-Sale-Order-Assignment-Message-{technician}",
		content_variables={
			"technician_name": technician_name,
			"order_id": doc.name,
		},
		event_label=_("Technician {0} accepted").format(technician_name),
	)


def bot_add_to_channel(bot, channel_id: str) -> str:
	"""
	Add the bot to a channel as a member

	If the bot is already a member of the channel, this function does nothing

	Returns the member_id of the bot in the channel
	"""

	existing_member = bot.is_member(channel_id)

	if not existing_member:
		raven_channel_member = frappe.get_doc(
			doctype="Raven Channel Member",
			user_id=bot.raven_user,
			channel_id=channel_id,
		)
		raven_channel_member.insert(ignore_permissions=True)
		return raven_channel_member.name
	else:
		return existing_member


def ensure_party_has_bot(party) -> str:
	"""Make sure a Customer or Realtor has a linked Raven Bot that exists, creating one if needed."""
	bot = get_party_raven_bot(party)
	if bot and frappe.db.exists("Raven Bot", bot):
		return bot

	frappe.log(f"{party.doctype} `{party.name}` has no Raven Bot (linked: `{bot}`). Creating...")
	if party.doctype == REALTOR_DOCTYPE:
		return party.ensure_raven_bot()

	create_customer_bot(party, None)
	return party.custom_raven_bot


def add_party_bot_to_channel(party, channel_id: str) -> str:
	"""Make sure a Customer or Realtor has a Raven Bot and that it is a member of the channel."""

	with as_user(SYSTEM_MANAGER_USER):
		bot = ensure_party_has_bot(party)

	bot_user = frappe.get_doc("Raven Bot", bot)
	with as_user(SYSTEM_MANAGER_USER):
		bot_add_to_channel(bot_user, channel_id)

	frappe.log(f"Raven Bot `{bot}` of {party.doctype} `{party.name}` is in Channel `{channel_id}`")
	return bot


def remove_party_bot_from_channel(party_doctype: str, party_name: str, channel_id: str):
	"""Remove a Customer's or Realtor's Raven Bot from the channel, if it is a member."""

	bot = frappe.db.get_value(party_doctype, party_name, party_field(party_doctype, "raven_bot"))
	raven_user = frappe.db.get_value("Raven Bot", bot, "raven_user") if bot else None
	if not raven_user:
		return

	members = frappe.get_all(
		"Raven Channel Member",
		filters={"channel_id": channel_id, "user_id": raven_user},
		pluck="name",
	)
	with as_user(SYSTEM_MANAGER_USER):
		for member in members:
			frappe.delete_doc("Raven Channel Member", member, ignore_permissions=True)

	if members:
		frappe.log(f"Removed Raven Bot `{bot}` of {party_doctype} `{party_name}` from Channel `{channel_id}`")


def _update_active_sales_order_on_new_ticket(party, sales_order_name: str):
	"""A new ticket becomes the party's active one, unless their current active ticket should be kept."""

	active_sales_order = get_party_active_sales_order(party)
	if active_sales_order and active_sales_order != sales_order_name:
		active_order = frappe.db.get_value(
			"Sales Order",
			active_sales_order,
			["docstatus", "custom_ticket_status"],
			as_dict=True,
		)
		if (
			active_order
			and active_order.docstatus != 2
			and active_order.custom_ticket_status not in INACTIVE_TICKET_STATUSES
			and KEEP_ACTIVE_TICKET_AS_ACTIVE_ON_NEW_TICKET
		):
			frappe.log(
				f"Keeping active Sales Order `{active_sales_order}` for {party.doctype} `{party.name}`"
			)
			return

	set_active_sales_order(party, sales_order_name)


def handle_sales_order_create(doc, method=None):
	frappe.log(f"Creating or updating Raven channel for Sales Order `{doc.name}`")
	workspace = "Customer communications"
	channel_name = doc.name
	existing_channel_name = frappe.db.exists(
		"Raven Channel",
		{"channel_name": channel_name, "workspace": workspace},
	)

	if existing_channel_name:
		frappe.log(f"Using existing Raven Channel `{existing_channel_name}` for Sales Order `{doc.name}`")
		raven_channel = frappe.get_doc("Raven Channel", existing_channel_name)
	else:
		with as_user(SYSTEM_MANAGER_USER):
			frappe.log(f"Creating Raven Channel `{channel_name}` for Sales Order `{doc.name}`")
			raven_channel = frappe.get_doc(
				{
					"doctype": "Raven Channel",
					"workspace": workspace,
					"channel_name": channel_name,
					"type": "Public",
				}
			)
			raven_channel.insert(ignore_permissions=True)

	with as_user(SYSTEM_MANAGER_USER):
		frappe.log(f"Linking raven channel {raven_channel.name} to Sales Order {doc.name}")
		doc.custom_raven_channel = raven_channel.name
		doc.save(ignore_permissions=True)

	# Same list the admin app's settings preview shows (technicians are left out of the role rule)
	auto_add = get_ticket_chat_auto_add_users()
	users_to_add = {user["user_id"] for user in auto_add["users"] if not user["skipped"]}
	existing_members = set(
		frappe.get_all(
			"Raven Channel Member",
			filters={"channel_id": raven_channel.name},
			pluck="user_id",
		)
	)
	members_to_add = sorted(users_to_add - existing_members)
	if members_to_add:
		with as_user(SYSTEM_MANAGER_USER):
			# nosemgrep: frappe-semgrep-rules.rules.security.frappe-codeinjection-eval
			frappe.call(
				"raven.api.raven_channel_member.add_channel_members",
				channel_id=raven_channel.name,
				members=members_to_add,
			)
		frappe.logger("spectrum_ps").info(
			"Added Raven Users %s to channel %s for Sales Order %s",
			members_to_add,
			raven_channel.name,
			doc.name,
		)
	for reason in (SKIPPED_NO_RAVEN_USER, SKIPPED_DISABLED):
		skipped = [user["user_id"] for user in auto_add["users"] if user["skipped"] == reason]
		if skipped:
			frappe.logger("spectrum_ps").warning(
				"Did not add users to channel %s for Sales Order %s (%s): %s",
				raven_channel.name,
				doc.name,
				reason,
				skipped,
			)

	if not doc.customer:
		frappe.log(f"Sales Order `{doc.name}` has no Customer linked")
		frappe.throw(
			_("Sales Order {0} must have a Customer before creating its Raven Channel.").format(doc.name)
		)

	# The customer and every linked realtor talk in this channel through their own Raven Bot, so
	# everyone on the Sales Order is in one group conversation
	for party_doctype, party in get_sales_order_parties(doc):
		frappe.log(f"Looking up {party_doctype} `{party}` for Sales Order `{doc.name}`")
		party_doc = frappe.get_doc(party_doctype, party)

		_update_active_sales_order_on_new_ticket(party_doc, doc.name)
		add_party_bot_to_channel(party_doc, raven_channel.name)

	# Send WhatsApp message to the customer and realtors for onboarding
	frappe.log("Sending welcome message to customer and realtors...")
	_enqueue_template_to_parties(
		doc,
		template=TEMPLATE_ORDER_GREETINGS,
		realtor_template=TEMPLATE_REALTOR_ORDER_GREETINGS,
		message_id=f"{doc.name}-welcome-message",
		content_variables={
			"order_id": doc.name,
			"company_name": "Spectrum PS",
		},
		event_label=_("Ticket received"),
	)


def handle_sales_order_remove(doc, method=None):
	channel_name = getattr(doc, "custom_raven_channel", None)
	if not channel_name:
		frappe.log(f"Sales Order `{doc.name}` has no Raven Channel to remove")
		return

	if not frappe.db.exists("Raven Channel", channel_name):
		frappe.log(f"Raven Channel `{channel_name}` for Sales Order `{doc.name}` was already removed")
		return

	frappe.log(f"Removing Raven Channel `{channel_name}` for Sales Order `{doc.name}`")
	with as_user(SYSTEM_MANAGER_USER):
		frappe.get_doc("Raven Channel", channel_name).delete(ignore_permissions=True)


def remove_technicians_on_complete(doc, method=None):
	if doc.get("custom_ticket_status") not in TECHNICIAN_INACTIVE_TICKET_STATES:
		return

	channel_id = doc.get("custom_raven_channel")

	if not channel_id or not frappe.db.exists("Raven Channel", channel_id):
		return

	assignments = frappe.get_all(
		"ToDo",
		filters={
			"reference_type": "Sales Order",
			"reference_name": doc.name,
			"allocated_to": ["is", "set"],
			"status": ["!=", "Cancelled"],
		},
		fields=["allocated_to"],
	)

	# Only remove technicians (users with the Technician role).
	for assignment in assignments:
		user_id = assignment.get("allocated_to")

		if not user_id:
			continue

		if not is_technician(user_id):
			continue

		# A System Manager who assigned themselves as technician keeps the chat,
		# same as when their ToDo is cancelled (todo.remove_assigned_user).
		if is_system_manager(user_id):
			continue

		if not frappe.db.exists("Raven User", user_id):
			continue

		if not frappe.db.exists(
			"Raven Channel Member",
			{"channel_id": channel_id, "user_id": user_id},
		):
			continue

		try:
			from raven.api.raven_channel_member import remove_channel_member

			with as_user(SYSTEM_MANAGER_USER):
				remove_channel_member(
					user_id=user_id,
					channel_id=channel_id,
				)

			frappe.logger("spectrum_ps").info(
				"Removed technician %s from inactive Sales Order channel %s",
				user_id,
				channel_id,
			)

		except Exception:
			log_error(
				title=f"Failed removing technician {user_id} from channel {channel_id}",
				message=frappe.get_traceback(),
				reference_doctype="Sales Order",
				reference_name=doc.name,
			)


def update_sales_order(doc, method=None):
	"""Sales Order saved: Compare with the previous saved state and route to the right handler."""

	before = doc.get_doc_before_save()

	old_status = before.get("custom_ticket_status") if before else None
	new_status = doc.get("custom_ticket_status")

	# Remove channel membership on transition into an inactive state.
	if new_status in TECHNICIAN_INACTIVE_TICKET_STATES and old_status != new_status:
		remove_technicians_on_complete(doc, method)

	# Preserve existing workflow notification behavior.
	if old_status == new_status:
		return

	if new_status in CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES:
		release_active_ticket(doc)

	if new_status == "Completed":
		handle_completed(doc)
	elif new_status == "Assigned":
		handle_assignment(doc)

	elif new_status == "Accepted":
		handle_accepted(doc)

	elif new_status == TICKET_STATUS_CLOSED:
		handle_closed(doc)


def release_active_ticket(doc, method=None):
	"""The ticket became inactive (Closed, Cancelled, or a cancelled Sales Order): stop it being anyone's
	active ticket now, rather than when they next write on WhatsApp.

	Every Customer and Realtor with this ticket as their active Sales Order moves to their next active
	ticket (the most recently modified one, as `get_active_sales_order_for_party` picks), or to none.
	"""
	for party_doctype in PARTY_DOCTYPES:
		field = party_field(party_doctype, "active_sales_order")
		for name in frappe.get_all(party_doctype, filters={field: doc.name}, pluck="name"):
			try:
				# This ticket is already inactive in the database, so it is skipped and replaced
				get_active_sales_order_for_party(frappe.get_doc(party_doctype, name))
			except Exception:
				log_error(
					title="Could not move active ticket",
					message=f"{party_doctype} {name}, ticket {doc.name}\n{frappe.get_traceback()}",
				)


def handle_closed(doc):
	"""Ticket closed (after Paid): its chat is now inactive, so say so in the channel."""
	post_ticket_system_message(
		doc.name,
		_(
			"Ticket {0} is Closed. This channel is now inactive: messages here are not sent to WhatsApp, "
			"and new WhatsApp messages from the customer or realtors no longer arrive here."
		).format(doc.name),
		event="ticket_closed",
	)


def sync_sales_order_realtors(doc, method=None):
	"""Sales Order saved: keep realtor bots in the ticket channel in line with the linked realtors.

	New Sales Orders are handled by `handle_sales_order_create`.
	"""

	before = doc.get_doc_before_save()
	if not before:
		return

	old_realtors = set(get_sales_order_realtors(before))
	new_realtors = get_sales_order_realtors(doc)
	added = [realtor for realtor in new_realtors if realtor not in old_realtors]
	removed = sorted(old_realtors - set(new_realtors))
	if not added and not removed:
		return

	channel_id = doc.get("custom_raven_channel")
	if not channel_id or not frappe.db.exists("Raven Channel", channel_id):
		frappe.log(f"Sales Order `{doc.name}` has no Raven Channel; not syncing realtors")
		return

	ticket_is_active = (
		doc.docstatus < 2 and doc.get("custom_ticket_status") not in CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES
	)

	for realtor in added:
		realtor_doc = frappe.get_doc(REALTOR_DOCTYPE, realtor)
		add_party_bot_to_channel(realtor_doc, channel_id)
		if ticket_is_active and not realtor_doc.active_sales_order:
			set_active_sales_order(realtor_doc, doc.name)

	for realtor in removed:
		remove_party_bot_from_channel(REALTOR_DOCTYPE, realtor, channel_id)
		if frappe.db.get_value(REALTOR_DOCTYPE, realtor, "active_sales_order") == doc.name:
			set_active_sales_order(frappe.get_doc(REALTOR_DOCTYPE, realtor), None)
