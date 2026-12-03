"""Members of a ticket's Raven channel, for the admin app's conversation details.

Staff see who is in a ticket's chat, labelled by their role, and add or remove staff and technicians.
Customers and realtors are in the chat through their Raven Bot because they are on the Sales Order, so
they are listed but can't be added or removed here: that is done by changing the ticket's customer or
realtors (see `sync_sales_order_realtors`), which also keeps WhatsApp and the active ticket in step.
"""

import frappe
from frappe import _

from spectrum_ps.config.logic_config import MANAGE_TICKET_CHAT_MEMBERS_ROLES
from spectrum_ps.messaging import CUSTOMER_DOCTYPE, REALTOR_DOCTYPE

SALES_ORDER = "Sales Order"

ROLE_CUSTOMER = "Customer"
ROLE_REALTOR = "Realtor"
ROLE_TECHNICIAN = "Technician"
ROLE_ADMINISTRATOR = "Administrator"
ROLE_STAFF = "Staff"

# Users with any of these roles are labelled Administrator
_ADMINISTRATOR_ROLES = ("System Manager", "Administrator")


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


def _user_roles(user_ids: list[str]) -> dict[str, str]:
	"""User id -> Technician / Administrator / Staff."""
	if not user_ids:
		return {}
	technicians = set(frappe.get_all("Technician", filters={"user": ["in", user_ids]}, pluck="user"))
	administrators = set(
		frappe.get_all(
			"Has Role",
			filters={"parenttype": "User", "parent": ["in", user_ids], "role": ["in", _ADMINISTRATOR_ROLES]},
			pluck="parent",
		)
	)
	administrators.add("Administrator")

	def role(user_id: str) -> str:
		if user_id in technicians:
			return ROLE_TECHNICIAN
		if user_id in administrators:
			return ROLE_ADMINISTRATOR
		return ROLE_STAFF

	return {user_id: role(user_id) for user_id in user_ids}


def _describe_raven_users(raven_users: list) -> list[dict]:
	"""Name, role label and image for Raven Users (rows with name, type, full_name, user_image)."""
	bots = [user.name for user in raven_users if user.type == "Bot"]
	people = [user.name for user in raven_users if user.type != "Bot"]
	parties = _bot_parties(bots)
	roles = _user_roles(people)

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

	described = _describe_raven_users(_raven_users(list(member_rows)))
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
	_check_can_manage(channel_id)
	current = set(frappe.get_all("Raven Channel Member", filters={"channel_id": channel_id}, pluck="user_id"))
	candidates = sorted(_workspace_members(channel_id) - current)
	users = [user for user in _raven_users(candidates) if user.type != "Bot" and user.enabled]
	return sorted(_describe_raven_users(users), key=_sort_key)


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

	for member in to_add:
		member_doc = frappe.get_doc(
			{"doctype": "Raven Channel Member", "channel_id": channel_id, "user_id": member}
		)
		# One "X added A, B" system message for the whole batch below, as Raven's own add does
		member_doc.flags.ignore_cache_invalidation = True
		member_doc.flags.ignore_system_message = True
		# Staff here are not channel admins; the permission check is _check_can_manage above
		member_doc.insert(ignore_permissions=True)

	if to_add:
		_after_members_added(channel_id, to_add)

	return {"added": to_add}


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
