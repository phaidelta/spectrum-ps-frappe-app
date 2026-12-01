import json

import frappe
from frappe import _
from frappe.desk.doctype.notification_log.notification_log import (
	enqueue_create_notification,
)

from spectrum_ps.config import (
	TEMPLATE_ORDER_COMPLETE,
	TEMPLATE_ORDER_GREETINGS,
	TEMPLATE_TECHNICIAN_ASSIGNMENT_ACCEPTED,
)
from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.config.logic_config import (
	CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES,
	INACTIVE_TICKET_STATUSES,
	KEEP_ACTIVE_TICKET_AS_ACTIVE_ON_NEW_TICKET,
	TECHNICIAN_INACTIVE_TICKET_STATES,
)
from spectrum_ps.context_managers import as_user
from spectrum_ps.messaging import get_sales_order_parties, get_sales_order_realtors, set_active_sales_order
from spectrum_ps.spectrum_ps.doc_events.customer import create_customer_bot
from spectrum_ps.utils import enqueue_outbound_sales_order_whatsapp_template, post_ticket_system_message


def _get_customer_name(customer: str):
	return frappe.db.get_value("Customer", customer, "customer_name") or customer


def _enqueue_template_to_parties(
	doc,
	template_id: str,
	message_id: str,
	content_variables: dict,
	event_label: str | None = None,
):
	"""Queue a WhatsApp template to the Sales Order's customer and each linked realtor.

	`customer_name` in the template variables is filled in per recipient. With `event_label`, a System
	message in the ticket channel notes who is being sent that notification.
	"""
	parties = get_sales_order_parties(doc)
	for party in parties:
		enqueue_outbound_sales_order_whatsapp_template(
			doc.name,
			party,
			template_id=template_id,
			message_id=message_id,
			content_variables={**content_variables, "customer_name": _get_customer_name(party)},
		)

	if event_label and parties:
		post_whatsapp_notification_note(doc, event_label, parties)


def post_whatsapp_notification_note(doc, event_label: str, parties: list[str]):
	"""System message in the ticket channel: which WhatsApp notification went to whom."""
	recipients = ", ".join(
		"{0} ({1})".format(
			_get_customer_name(party), _("Customer") if party == doc.customer else _("Realtor")
		)
		for party in parties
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
		template_id=TEMPLATE_ORDER_COMPLETE,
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
		template_id=TEMPLATE_TECHNICIAN_ASSIGNMENT_ACCEPTED,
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


def ensure_customer_has_bot(customer):
	if not customer.custom_raven_bot:
		frappe.log(f"Customer `{customer.name}` has no linked Raven Bot. Creating...")
		create_customer_bot(customer, None)
		# frappe.throw(
		# 	_("Customer {0} must have a Raven Bot before creating a Sales Order.").format(customer.name)
		# )

	elif not frappe.db.exists("Raven Bot", customer.custom_raven_bot):
		frappe.log(
			f"Linked Raven Bot `{customer.custom_raven_bot}` does not exist for Customer `{customer.name}`. Creating..."
		)
		create_customer_bot(customer, None)
		# frappe.throw(
		# 	_("Raven Bot {0} linked to Customer {1} does not exist.").format(
		# 		customer.custom_raven_bot, customer.name
		# 	)
		# )

	return customer.custom_raven_bot


def add_customer_bot_to_channel(customer, channel_id: str) -> str:
	"""Make sure the customer (or realtor) has a Raven Bot and that it is a member of the channel."""

	with as_user(SYSTEM_MANAGER_USER):
		bot = ensure_customer_has_bot(customer)

	bot_user = frappe.get_doc("Raven Bot", bot)
	with as_user(SYSTEM_MANAGER_USER):
		bot_add_to_channel(bot_user, channel_id)

	frappe.log(f"Raven Bot `{bot}` of Customer `{customer.name}` is in Channel `{channel_id}`")
	return bot


def remove_customer_bot_from_channel(customer_name: str, channel_id: str):
	"""Remove a customer's (or realtor's) Raven Bot from the channel, if it is a member."""

	bot = frappe.db.get_value("Customer", customer_name, "custom_raven_bot")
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
		frappe.log(f"Removed Raven Bot `{bot}` of Customer `{customer_name}` from Channel `{channel_id}`")


def _update_active_sales_order_on_new_ticket(customer, sales_order_name: str):
	"""A new ticket becomes the party's active one, unless their current active ticket should be kept."""

	active_sales_order = customer.custom_active_sales_order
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
			frappe.log(f"Keeping active Sales Order `{active_sales_order}` for Customer `{customer.name}`")
			return

	set_active_sales_order(customer, sales_order_name)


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

	settings = frappe.get_single("Spectrum PS Ticket Settings")
	users_to_add = {user.user for user in settings.users_to_add_to_chat_channels if user.user}
	if settings.add_all_administrators:
		users_to_add.update(
			frappe.get_all(
				"Has Role",
				filters={"role": "Administrator", "parenttype": "User"},
				pluck="parent",
			)
		)
		# TODO: Split this off into its own toggle
		users_to_add.update(
			frappe.get_all(
				"Has Role",
				filters={"role": "System Manager", "parenttype": "User"},
				pluck="parent",
			)
		)

	existing_members = set(
		frappe.get_all(
			"Raven Channel Member",
			filters={"channel_id": raven_channel.name},
			pluck="user_id",
		)
	)
	members_to_add = sorted(users_to_add - existing_members)
	raven_users = (
		set(
			frappe.get_all(
				"Raven User",
				filters={"name": ["in", members_to_add]},
				pluck="name",
			)
		)
		if members_to_add
		else set()
	)
	users_without_raven_user = sorted(set(members_to_add) - raven_users)
	members_to_add = sorted(raven_users)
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
	if users_without_raven_user:
		frappe.logger("spectrum_ps").warning(
			"Did not add users without a Raven User record to channel %s for Sales Order %s: %s",
			raven_channel.name,
			doc.name,
			users_without_raven_user,
		)

	if not doc.customer:
		frappe.log(f"Sales Order `{doc.name}` has no Customer linked")
		frappe.throw(
			_("Sales Order {0} must have a Customer before creating its Raven Channel.").format(doc.name)
		)

	# The customer and every linked realtor talk in this channel through their own Raven Bot
	for party in get_sales_order_parties(doc):
		frappe.log(f"Looking up Customer `{party}` for Sales Order `{doc.name}`")
		party_doc = frappe.get_doc("Customer", party)

		_update_active_sales_order_on_new_ticket(party_doc, doc.name)
		add_customer_bot_to_channel(party_doc, raven_channel.name)

	# Send WhatsApp message to the customer and realtors for onboarding
	frappe.log("Sending welcome message to customer and realtors...")
	_enqueue_template_to_parties(
		doc,
		template_id=TEMPLATE_ORDER_GREETINGS,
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

	# Only remove users explicitly registered as technicians.
	for assignment in assignments:
		user_id = assignment.get("allocated_to")

		if not user_id:
			continue

		is_technician = frappe.db.exists("Technician", {"user": user_id})

		if not is_technician:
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
			frappe.log_error(
				frappe.get_traceback(),
				f"Failed removing technician {user_id} from channel {channel_id}",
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

	if new_status == "Completed":
		handle_completed(doc)
	elif new_status == "Assigned":
		handle_assignment(doc)

	elif new_status == "Accepted":
		handle_accepted(doc)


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
		realtor_doc = frappe.get_doc("Customer", realtor)
		add_customer_bot_to_channel(realtor_doc, channel_id)
		if ticket_is_active and not realtor_doc.custom_active_sales_order:
			set_active_sales_order(realtor_doc, doc.name)

	for realtor in removed:
		remove_customer_bot_from_channel(realtor, channel_id)
		if frappe.db.get_value("Customer", realtor, "custom_active_sales_order") == doc.name:
			set_active_sales_order(frappe.get_doc("Customer", realtor), None)
