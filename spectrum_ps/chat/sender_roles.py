"""Which role a staff member is shown with in a ticket's chat: `Name (Technician)` or `Name (Administrator)`.

One rule for the admin app, the technician app, the chat members dialog and WhatsApp:

- Technician (has the Technician role; a Technician record alone does not count): Technician.
- Administrator or System Manager role (or the Administrator user): Administrator.
- Both: Technician on tickets they are assigned to (an open, not cancelled, ToDo on the Sales Order),
  Administrator everywhere else.
- Neither: Staff, shown without a role.

Customers and realtors write through their Raven bot and are labelled `Customer` / `Realtor` elsewhere
(`chat.members._bot_parties`, the chat apps' bot lookups, `raven_message.whatsapp_party_label`).
"""

import frappe

from spectrum_ps.technicians import technician_user_ids

SALES_ORDER = "Sales Order"

ROLE_CUSTOMER = "Customer"
ROLE_REALTOR = "Realtor"
ROLE_TECHNICIAN = "Technician"
ROLE_ADMINISTRATOR = "Administrator"
ROLE_STAFF = "Staff"

# Users with any of these roles are administrators
ADMINISTRATOR_ROLES = ("System Manager", "Administrator")


def ticket_for_channel(channel_id: str | None) -> str | None:
	"""The Sales Order whose chat this Raven channel is, or None."""
	if not channel_id:
		return None
	return frappe.db.get_value(SALES_ORDER, {"custom_raven_channel": channel_id}, "name")


def ticket_assignees(ticket: str | None) -> set[str]:
	"""Users assigned to the ticket: an open or closed (not cancelled) ToDo on the Sales Order."""
	if not ticket:
		return set()
	return set(
		frappe.get_all(
			"ToDo",
			filters={
				"reference_type": SALES_ORDER,
				"reference_name": ticket,
				"allocated_to": ["is", "set"],
				"status": ["!=", "Cancelled"],
			},
			pluck="allocated_to",
		)
	)


def staff_roles(user_ids: list[str], ticket: str | None = None) -> dict[str, str]:
	"""User id -> Technician / Administrator / Staff, for the given ticket's chat."""
	user_ids = [user_id for user_id in dict.fromkeys(user_ids) if user_id]
	if not user_ids:
		return {}
	technicians = technician_user_ids(user_ids)
	administrators = set(
		frappe.get_all(
			"Has Role",
			filters={"parenttype": "User", "parent": ["in", user_ids], "role": ["in", ADMINISTRATOR_ROLES]},
			pluck="parent",
		)
	)
	administrators.add("Administrator")
	# Only someone who is both needs the ticket's assignments
	assignees = ticket_assignees(ticket) if technicians & administrators else set()

	def role(user_id: str) -> str:
		is_technician = user_id in technicians
		is_administrator = user_id in administrators
		if is_technician and is_administrator:
			return ROLE_TECHNICIAN if user_id in assignees else ROLE_ADMINISTRATOR
		if is_technician:
			return ROLE_TECHNICIAN
		if is_administrator:
			return ROLE_ADMINISTRATOR
		return ROLE_STAFF

	return {user_id: role(user_id) for user_id in user_ids}


def staff_role(user_id: str, ticket: str | None = None) -> str:
	return staff_roles([user_id], ticket).get(user_id, ROLE_STAFF)


def with_role(name: str, role: str | None) -> str:
	"""`Name (Role)`, or just the name for Staff or an unknown role."""
	name = (name or "").strip()
	return f"{name} ({role})" if role and role != ROLE_STAFF else name


@frappe.whitelist(methods=["GET", "POST"])
def get_sender_roles(channel_id: str, users: list[str] | str) -> dict[str, str | None]:
	"""The role each staff user is shown with in this channel: Technician, Administrator, or None (Staff).

	Used by the admin and technician chat apps to label message senders. Bots are not looked up here.
	"""
	frappe.has_permission("Raven Channel", doc=channel_id, throw=True)
	users = frappe.parse_json(users) if isinstance(users, str) else users
	if not isinstance(users, list):
		frappe.throw(frappe._("users must be a list of user ids."))
	roles = staff_roles([str(user) for user in users], ticket_for_channel(channel_id))
	return {user_id: (None if role == ROLE_STAFF else role) for user_id, role in roles.items()}
