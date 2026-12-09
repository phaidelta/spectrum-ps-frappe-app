"""Members of a ticket's Raven channel, for the admin app's conversation details.

Staff see who is in a ticket's chat, labelled by their role, and add or remove staff and technicians.
Customers and realtors are in the chat through their Raven Bot because they are on the Sales Order, so
they are listed but can't be added or removed here: that is done by changing the ticket's customer or
realtors (see `sync_sales_order_realtors`), which also keeps WhatsApp and the active ticket in step.

Someone who is not in a ticket's chat can't send messages in it. `get_my_membership` tells the admin app
whether the current user is in the chat and, if not, why and whether they may add themselves
(`join_chat`, for `JOIN_TICKET_CHAT_ROLES`).
"""

import frappe
from frappe import _

from spectrum_ps.chat.sender_roles import (
	ROLE_ADMINISTRATOR,
	ROLE_CUSTOMER,
	ROLE_REALTOR,
	ROLE_STAFF,
	ROLE_TECHNICIAN,
	staff_roles,
)
from spectrum_ps.config.logic_config import JOIN_TICKET_CHAT_ROLES, MANAGE_TICKET_CHAT_MEMBERS_ROLES
from spectrum_ps.messaging import CUSTOMER_DOCTYPE, REALTOR_DOCTYPE
from spectrum_ps.technicians import is_technician

SALES_ORDER = "Sales Order"

# Why the current user is not in a ticket's chat (`get_my_membership`)
NOT_MEMBER_TECHNICIAN = "technician"
NOT_MEMBER_NOT_ADDED = "not_added"


def _ticket_for_channel(channel_id: str) -> str:
	"""The Sales Order whose chat this channel is. Throws if the channel isn't a ticket's."""
	ticket = frappe.db.get_value(SALES_ORDER, {"custom_raven_channel": channel_id}, "name")
	if not ticket:
		frappe.throw(
			_("Conversation {0} is not a ticket's chat.").format(channel_id), frappe.DoesNotExistError
		)
	return ticket


def can_manage_members(user: str | None = None) -> bool:
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return bool(set(frappe.get_roles(user)) & set(MANAGE_TICKET_CHAT_MEMBERS_ROLES))


def _check_can_read(channel_id: str) -> str:
	ticket = _ticket_for_channel(channel_id)
	frappe.has_permission("Raven Channel", doc=channel_id, throw=True)
	return ticket


def _check_can_manage(channel_id: str) -> str:
	ticket = _check_can_read(channel_id)
	if not can_manage_members():
		frappe.throw(_("You are not allowed to change who is in a ticket's chat."), frappe.PermissionError)
	frappe.has_permission(SALES_ORDER, "write", doc=ticket, throw=True)
	return ticket


def _bot_parties(bot_ids: list[str]) -> dict[str, tuple[str, str, str]]:
	"""Bot id -> (party doctype, party name, display name) for customer and realtor bots."""
	if not bot_ids:
		return {}
	parties = {}
	for party in frappe.get_all(
		CUSTOMER_DOCTYPE,
		filters={"custom_raven_bot": ["in", bot_ids]},
		fields=["name", "customer_name", "custom_raven_bot"],
	):
		parties[party.custom_raven_bot] = (CUSTOMER_DOCTYPE, party.name, party.customer_name or party.name)
	# A realtor's bot wins over a customer's, as in the chat apps (it can't really be both)
	for party in frappe.get_all(
		REALTOR_DOCTYPE,
		filters={"raven_bot": ["in", bot_ids]},
		fields=["name", "realtor_name", "raven_bot"],
	):
		parties[party.raven_bot] = (REALTOR_DOCTYPE, party.name, party.realtor_name or party.name)
	return parties


def _user_roles(user_ids: list[str], ticket: str | None = None) -> dict[str, str]:
	"""User id -> Technician / Administrator / Staff in this ticket's chat (see `chat.sender_roles`)."""
	return staff_roles(user_ids, ticket)


def _describe_raven_users(raven_users: list, ticket: str | None = None) -> list[dict]:
	"""Name, role label and image for Raven Users (rows with name, type, full_name, user_image)."""
	bots = [user.name for user in raven_users if user.type == "Bot"]
	people = [user.name for user in raven_users if user.type != "Bot"]
	parties = _bot_parties(bots)
	roles = _user_roles(people, ticket)

	described = []
	for user in raven_users:
		entry = {
			"user_id": user.name,
			"type": user.type,
			"full_name": (user.full_name or "").strip() or user.name,
			"user_image": user.user_image,
			"role": None,
			"party_doctype": None,
			"party_name": None,
		}
		if user.type == "Bot":
			party = parties.get(user.name)
			if party:
				party_doctype, party_name, display_name = party
				entry.update(
					full_name=display_name,
					role=ROLE_REALTOR if party_doctype == REALTOR_DOCTYPE else ROLE_CUSTOMER,
					party_doctype=party_doctype,
					party_name=party_name,
				)
		else:
			entry["role"] = roles.get(user.name, ROLE_STAFF)
		described.append(entry)
	return described


def _raven_users(names: list[str]) -> list:
	if not names:
		return []
	return frappe.get_all(
		"Raven User",
		filters={"name": ["in", names]},
		fields=["name", "type", "full_name", "user_image", "enabled"],
	)


_ROLE_ORDER = {ROLE_CUSTOMER: 0, ROLE_REALTOR: 1, ROLE_TECHNICIAN: 2, ROLE_ADMINISTRATOR: 3, ROLE_STAFF: 4}


def _sort_key(entry: dict):
	return (_ROLE_ORDER.get(entry["role"], 5), entry["full_name"].lower())


@frappe.whitelist(methods=["GET"])
def get_members(channel_id: str) -> dict:
	"""Who is in a ticket's chat, each with a role label and whether the current user may remove them.

	Customers and realtors (their bots) are never removable here.
	"""
	ticket = _check_can_read(channel_id)
	members = frappe.get_all(
		"Raven Channel Member",
		filters={"channel_id": channel_id},
		fields=["name", "user_id", "is_admin"],
	)
	member_rows = {member.user_id: member for member in members}
	can_manage = can_manage_members()

	described = _describe_raven_users(_raven_users(list(member_rows)), ticket)
	for entry in described:
		entry["is_admin"] = bool(member_rows[entry["user_id"]].is_admin)
		entry["removable"] = can_manage and entry["type"] != "Bot"

	return {
		"ticket": ticket,
		"can_manage": can_manage,
		"members": sorted(described, key=_sort_key),
	}


def _workspace_members(channel_id: str) -> set[str]:
	workspace = frappe.db.get_value("Raven Channel", channel_id, "workspace")
	if not workspace:
		return set()
	return set(frappe.get_all("Raven Workspace Member", filters={"workspace": workspace}, pluck="user"))


@frappe.whitelist(methods=["GET"])
def get_addable_users(channel_id: str) -> list[dict]:
	"""Raven Users (people, not bots) in the channel's workspace who are not in the chat yet."""
	ticket = _check_can_manage(channel_id)
	current = set(frappe.get_all("Raven Channel Member", filters={"channel_id": channel_id}, pluck="user_id"))
	candidates = sorted(_workspace_members(channel_id) - current)
	users = [user for user in _raven_users(candidates) if user.type != "Bot" and user.enabled]
	return sorted(_describe_raven_users(users, ticket), key=_sort_key)


@frappe.whitelist(methods=["POST"])
def add_members(channel_id: str, members: list[str] | str) -> dict:
	"""Add staff or technicians (Raven Users in the channel's workspace) to a ticket's chat."""
	_check_can_manage(channel_id)
	members = frappe.parse_json(members) if isinstance(members, str) else members
	if not isinstance(members, list) or not members:
		frappe.throw(_("Choose who to add."))

	workspace_members = _workspace_members(channel_id)
	users = {user.name: user for user in _raven_users(list(set(members)))}
	current = set(frappe.get_all("Raven Channel Member", filters={"channel_id": channel_id}, pluck="user_id"))

	to_add = []
	for member in dict.fromkeys(members):
		user = users.get(member)
		if not user:
			frappe.throw(_("{0} is not a chat user.").format(member))
		if user.type == "Bot":
			frappe.throw(
				_("Customers and realtors join the chat from the ticket. Add them to the ticket instead.")
			)
		if not user.enabled:
			frappe.throw(_("{0} is disabled.").format(user.full_name or member))
		if member not in workspace_members:
			frappe.throw(_("{0} is not in this chat's workspace.").format(user.full_name or member))
		if member not in current:
			to_add.append(member)

	_insert_members(channel_id, to_add)
	return {"added": to_add}


def _insert_members(channel_id: str, to_add: list[str]):
	"""Insert Raven Channel Member rows. Callers check permission first: staff are not channel admins."""
	for member in to_add:
		member_doc = frappe.get_doc(
			{"doctype": "Raven Channel Member", "channel_id": channel_id, "user_id": member}
		)
		# One "X added A, B" system message for the whole batch below, as Raven's own add does
		member_doc.flags.ignore_cache_invalidation = True
		member_doc.flags.ignore_system_message = True
		member_doc.insert(ignore_permissions=True)

	if to_add:
		_after_members_added(channel_id, to_add)


def _after_members_added(channel_id: str, members: list[str]):
	"""What Raven's `add_channel_members` does after inserting: one system message, cache cleared."""
	from raven.utils import create_members_added_system_message, delete_channel_members_cache

	channel = frappe.get_cached_doc("Raven Channel", channel_id)
	if not channel.is_direct_message and channel.type != "Open":
		create_members_added_system_message(channel_id, members)
	delete_channel_members_cache(channel_id)


@frappe.whitelist(methods=["POST"])
def remove_member(channel_id: str, user_id: str) -> dict:
	"""Remove a staff member or technician from a ticket's chat. Customers and realtors can't be removed."""
	_check_can_manage(channel_id)
	if frappe.db.get_value("Raven User", user_id, "type") == "Bot":
		frappe.throw(
			_(
				"Customers and realtors are in the chat because they are on the ticket. Change the ticket instead."
			)
		)

	member = frappe.db.get_value(
		"Raven Channel Member", {"channel_id": channel_id, "user_id": user_id}, "name"
	)
	if not member:
		frappe.throw(_("{0} is not in this chat.").format(user_id))

	frappe.delete_doc("Raven Channel Member", member, ignore_permissions=True, delete_permanently=True)
	return {"removed": user_id}


def can_join_self(user: str | None = None) -> bool:
	"""Whether the user may add themselves to a ticket's chat (`JOIN_TICKET_CHAT_ROLES`)."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return bool(set(frappe.get_roles(user)) & set(JOIN_TICKET_CHAT_ROLES))


def _is_member(channel_id: str, user: str) -> bool:
	return bool(frappe.db.exists("Raven Channel Member", {"channel_id": channel_id, "user_id": user}))


def _join_blocked_reason(channel_id: str, ticket: str, user: str) -> str | None:
	"""Why the user can't add themselves even with a join role, or None if they can."""
	raven_user = frappe.db.get_value("Raven User", user, ["type", "enabled"], as_dict=True)
	if not raven_user or raven_user.type == "Bot":
		return _("You don't have a chat account (Raven User) yet.")
	if not raven_user.enabled:
		return _("Your chat account (Raven User) is disabled.")
	if user not in _workspace_members(channel_id):
		return _("You are not a member of this chat's Raven workspace.")
	if not frappe.has_permission(SALES_ORDER, "write", doc=ticket):
		return _("You can't edit ticket {0}.").format(ticket)
	return None


@frappe.whitelist(methods=["GET"])
def get_my_membership(channel_id: str) -> dict:
	"""Whether the current user is in a ticket's chat, and if not, why and whether they can join.

	`reason` is `technician` when the user has the Technician role (the auto-add rule for administrators
	leaves technicians out, and technicians leave the chat when they are unassigned or the ticket is
	done), else `not_added` (not auto-added when the ticket was created, or removed since). `can_join` is
	true for `JOIN_TICKET_CHAT_ROLES` unless `join_blocked` says why not.
	"""
	ticket = _check_can_read(channel_id)
	user = frappe.session.user
	result = {
		"ticket": ticket,
		"is_member": _is_member(channel_id, user),
		"reason": None,
		"can_join": False,
		"join_blocked": None,
	}
	if result["is_member"]:
		return result

	result["reason"] = NOT_MEMBER_TECHNICIAN if is_technician(user) else NOT_MEMBER_NOT_ADDED
	if can_join_self(user):
		result["join_blocked"] = _join_blocked_reason(channel_id, ticket, user)
		result["can_join"] = result["join_blocked"] is None
	return result


@frappe.whitelist(methods=["POST"])
def join_chat(channel_id: str) -> dict:
	"""Add the current user to a ticket's chat. Only for `JOIN_TICKET_CHAT_ROLES`."""
	ticket = _check_can_read(channel_id)
	user = frappe.session.user
	if not can_join_self(user):
		frappe.throw(
			_("Only a System Manager can add themselves to a ticket's chat."), frappe.PermissionError
		)
	if _is_member(channel_id, user):
		return {"added": []}
	blocked = _join_blocked_reason(channel_id, ticket, user)
	if blocked:
		frappe.throw(blocked, frappe.PermissionError)
	_insert_members(channel_id, [user])
	return {"added": [user]}
