"""Realtime events for the admin and technician apps.

The apps used to listen to Frappe's and Raven's own socket.io events (`list_update`, Raven's
`message_created`, `raven:unread_channel_count_updated`, ...). Those depend on the client joining the
right document/doctype rooms and on Raven's payloads, which did not update the apps reliably on the
deployed site. These handlers publish a small set of app events instead, each sent to the users it
concerns (Frappe's per-user room, which every logged-in socket joins), after the transaction commits:

- `spectrum_ps:ticket_updated`: a ticket (Sales Order) changed, or its technician assignment did.
- `spectrum_ps:chat_message`: a message was created, updated (edited, or its file attached) or deleted
  in a ticket's chat channel. Carries the message itself, so the apps don't need another request.
- `spectrum_ps:ticket_channel_membership`: the user was added to or removed from a ticket's channel.

Handlers never raise: a realtime problem must not block the save that triggered it.
"""

import frappe

from spectrum_ps.logger import get_logger

logger = get_logger()

TICKET_UPDATED_EVENT = "spectrum_ps:ticket_updated"
CHAT_MESSAGE_EVENT = "spectrum_ps:chat_message"
CHANNEL_MEMBERSHIP_EVENT = "spectrum_ps:ticket_channel_membership"

SALES_ORDER = "Sales Order"

# Raven Message fields sent with `spectrum_ps:chat_message`, matching what the apps' message mapper reads
MESSAGE_FIELDS = (
	"name",
	"owner",
	"creation",
	"modified",
	"channel_id",
	"text",
	"content",
	"file",
	"message_type",
	"is_reply",
	"linked_message",
	"is_edited",
	"is_forwarded",
	"is_bot_message",
	"bot",
	"is_thread",
	"thumbnail_width",
	"thumbnail_height",
	"file_thumbnail",
	"blurhash",
	"link_doctype",
	"link_document",
	"poll_id",
	"hide_link_preview",
)


def _system_managers() -> set[str]:
	"""Enabled desk users with System Manager: they see every ticket in the admin app."""
	return set(
		frappe.get_all(
			"User",
			filters={
				"enabled": 1,
				"user_type": "System User",
				"name": ["in", _users_with_role("System Manager")],
			},
			pluck="name",
		)
	)


def _users_with_role(role: str) -> list[str]:
	return frappe.get_all(
		"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent", distinct=True
	) or [""]


def _channel_users(channel_id: str | None) -> set[str]:
	"""Members of a Raven channel that are real users (not customer/realtor bots)."""
	if not channel_id:
		return set()
	members = frappe.get_all("Raven Channel Member", filters={"channel_id": channel_id}, pluck="user_id")
	if not members:
		return set()
	return set(frappe.get_all("User", filters={"name": ["in", members], "enabled": 1}, pluck="name"))


def _assignees(sales_order_name: str) -> set[str]:
	return set(
		frappe.get_all(
			"ToDo",
			filters={
				"reference_type": SALES_ORDER,
				"reference_name": sales_order_name,
				"status": ["!=", "Cancelled"],
				"allocated_to": ["is", "set"],
			},
			pluck="allocated_to",
		)
	)


def _publish(event: str, payload: dict, users: set[str]):
	for user in sorted(user for user in users if user and user != "Guest"):
		frappe.publish_realtime(event, payload, user=user, after_commit=True)


def _ticket_for_channel(channel_id: str | None):
	if not channel_id:
		return None
	return frappe.db.get_value(SALES_ORDER, {"custom_raven_channel": channel_id}, "name")


# Tickets


def publish_ticket_updated(sales_order_name: str, event: str, extra_users: set[str] | None = None):
	"""Tell everyone concerned with a ticket that it changed: staff, its chat members and technicians."""
	try:
		ticket = frappe.db.get_value(
			SALES_ORDER,
			sales_order_name,
			["name", "custom_ticket_status", "docstatus", "modified", "custom_raven_channel", "customer"],
			as_dict=True,
		)
		if not ticket:
			# Deleted: only the staff and the given users can be told
			ticket = frappe._dict(name=sales_order_name)

		assignees = _assignees(sales_order_name)
		payload = {
			"ticket_id": ticket.name,
			"event": event,
			"status": ticket.get("custom_ticket_status"),
			"docstatus": ticket.get("docstatus"),
			"modified": str(ticket.get("modified") or ""),
			"channel_id": ticket.get("custom_raven_channel"),
			"customer": ticket.get("customer"),
			"assigned_to": sorted(assignees),
		}
		users = (
			_system_managers()
			| _channel_users(ticket.get("custom_raven_channel"))
			| assignees
			| (extra_users or set())
		)
		_publish(TICKET_UPDATED_EVENT, payload, users)
	except Exception:
		logger.exception("Failed to publish %s for %s", TICKET_UPDATED_EVENT, sales_order_name)


def on_sales_order_change(doc, method=None):
	"""Sales Order inserted, saved (before or after submit), cancelled."""
	event = {
		"after_insert": "created",
		"on_cancel": "cancelled",
	}.get(method or "", "updated")
	if method == "on_update" and doc.flags.in_insert:
		return  # after_insert already told everyone
	publish_ticket_updated(doc.name, event)


def on_sales_order_trash(doc, method=None):
	publish_ticket_updated(doc.name, "deleted", extra_users=_assignees(doc.name))


def on_todo_change(doc, method=None):
	"""A technician was assigned to or unassigned from a ticket."""
	if doc.reference_type != SALES_ORDER or not doc.reference_name:
		return
	if method == "on_update" and (doc.flags.in_insert or not doc.has_value_changed("status")):
		return  # after_insert handles new assignments; other saves don't change who is assigned
	# The (un)assigned user must hear about it even when they are no longer an assignee
	publish_ticket_updated(doc.reference_name, "assignment", extra_users={doc.allocated_to})


# Chat


def _publish_chat_message(doc, event: str):
	try:
		ticket_id = _ticket_for_channel(doc.channel_id)
		if not ticket_id:
			return  # only ticket channels are used by the apps
		payload = {
			"event": event,
			"ticket_id": ticket_id,
			"channel_id": doc.channel_id,
			"message_id": doc.name,
			"sender": doc.owner,
			"message_details": {field: doc.get(field) for field in MESSAGE_FIELDS},
		}
		payload["message_details"]["creation"] = str(doc.get("creation") or "")
		payload["message_details"]["modified"] = str(doc.get("modified") or "")
		users = _channel_users(doc.channel_id) | _system_managers()
		_publish(CHAT_MESSAGE_EVENT, payload, users)
	except Exception:
		logger.exception("Failed to publish %s for %s", CHAT_MESSAGE_EVENT, doc.name)


def on_raven_message_insert(doc, method=None):
	_publish_chat_message(doc, "created")


def on_raven_message_update(doc, method=None):
	if doc.flags.in_insert:
		return  # after_insert sends "created"
	_publish_chat_message(doc, "updated")


def on_raven_message_trash(doc, method=None):
	_publish_chat_message(doc, "deleted")


# Channel membership


def _publish_membership(doc, event: str):
	try:
		user = doc.user_id
		if not user or not frappe.db.exists("User", user):
			return  # customer/realtor bots don't use the apps
		ticket_id = _ticket_for_channel(doc.channel_id)
		if not ticket_id:
			return
		_publish(
			CHANNEL_MEMBERSHIP_EVENT,
			{"event": event, "ticket_id": ticket_id, "channel_id": doc.channel_id, "user": user},
			{user},
		)
	except Exception:
		logger.exception("Failed to publish %s for %s", CHANNEL_MEMBERSHIP_EVENT, doc.name)


def on_channel_member_insert(doc, method=None):
	_publish_membership(doc, "added")


def on_channel_member_trash(doc, method=None):
	_publish_membership(doc, "removed")
