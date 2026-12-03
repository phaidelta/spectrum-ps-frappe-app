"""Who is added automatically to a new ticket's chat (Raven channel).

`Spectrum PS Ticket Settings` decides it:

- every user in the `users_to_add_to_chat_channels` table ("manual"), and
- when `add_all_administrators` is on, every user with the Administrator or System Manager role
  ("role"), except technicians: a user with the Technician role or a Technician record is left out
  of the role rule, so they only see tickets assigned to them. Listing a technician in the table
  still adds them.

Disabled users and users without a Raven User are never added. The Sales Order hook and the admin
app's settings preview both use `get_auto_add_candidates`, so the preview shows exactly who the hook
adds.
"""

import frappe

SETTINGS_DOCTYPE = "Spectrum PS Ticket Settings"

AUTO_ADD_ROLES = ("Administrator", "System Manager")
TECHNICIAN_ROLE = "Technician"

REASON_MANUAL = "manual"
REASON_ROLE = "role"

EXCLUDED_TECHNICIAN = "technician"
SKIPPED_DISABLED = "disabled"
SKIPPED_NO_RAVEN_USER = "no_raven_user"


def _users_with_roles(roles) -> dict[str, list[str]]:
	"""User id -> which of `roles` the user has."""
	user_roles: dict[str, list[str]] = {}
	for row in frappe.get_all(
		"Has Role",
		filters={"parenttype": "User", "role": ["in", list(roles)]},
		fields=["parent", "role"],
	):
		user_roles.setdefault(row.parent, [])
		if row.role not in user_roles[row.parent]:
			user_roles[row.parent].append(row.role)
	return user_roles


def _technician_user_ids(user_ids: list[str]) -> set[str]:
	"""Users with the Technician role or a Technician record."""
	if not user_ids:
		return set()
	with_role = frappe.get_all(
		"Has Role",
		filters={"parenttype": "User", "parent": ["in", user_ids], "role": TECHNICIAN_ROLE},
		pluck="parent",
	)
	with_record = frappe.get_all("Technician", filters={"user": ["in", user_ids]}, pluck="user")
	return set(with_role) | set(with_record)


def _user_details(user_ids: list[str]) -> dict[str, frappe._dict]:
	if not user_ids:
		return {}
	return {
		user.name: user
		for user in frappe.get_all(
			"User", filters={"name": ["in", user_ids]}, fields=["name", "full_name", "enabled"]
		)
	}


def _raven_user_ids(user_ids: list[str]) -> set[str]:
	if not user_ids:
		return set()
	return set(frappe.get_all("Raven User", filters={"name": ["in", user_ids]}, pluck="name"))


def _parse_manual_users(users) -> list[str]:
	"""User ids from the settings table rows, or a list (or JSON list) of ids."""
	if isinstance(users, str):
		users = frappe.parse_json(users) if users.strip() else []
	ids = []
	for user in users or []:
		user_id = user.get("user") if isinstance(user, dict) else user
		if user_id and user_id not in ids:
			ids.append(user_id)
	return ids


def get_auto_add_candidates(add_all_administrators: bool, manual_users) -> dict:
	"""Everyone the settings would add to a new ticket's chat, and who is left out and why.

	Returns `{"users": [...], "excluded": [...]}`. Each entry has `user_id`, `full_name`, `reasons`
	(`manual` and/or `role`), `roles` (the auto-add roles the user has), and `skipped` (None when
	the user is added, else `disabled` or `no_raven_user`). `excluded` lists administrators the role
	rule leaves out, with `excluded: "technician"`.
	"""
	manual_ids = _parse_manual_users(manual_users)
	role_holders = _users_with_roles(AUTO_ADD_ROLES) if add_all_administrators else {}
	technicians = _technician_user_ids(sorted(role_holders))

	reasons: dict[str, list[str]] = {}
	for user_id in manual_ids:
		reasons.setdefault(user_id, []).append(REASON_MANUAL)
	excluded_ids = []
	for user_id in role_holders:
		if user_id in technicians:
			if user_id not in reasons:
				excluded_ids.append(user_id)
			continue
		reasons.setdefault(user_id, []).append(REASON_ROLE)

	details = _user_details(sorted(set(reasons) | set(excluded_ids)))
	raven_users = _raven_user_ids(sorted(reasons))

	def entry(user_id: str) -> dict:
		user = details.get(user_id)
		return {
			"user_id": user_id,
			"full_name": ((user.full_name if user else "") or "").strip() or user_id,
			"roles": role_holders.get(user_id, []),
		}

	users = []
	for user_id, user_reasons in reasons.items():
		user = details.get(user_id)
		skipped = None
		if user is None or not user.enabled:
			skipped = SKIPPED_DISABLED
		elif user_id not in raven_users:
			skipped = SKIPPED_NO_RAVEN_USER
		users.append({**entry(user_id), "reasons": user_reasons, "skipped": skipped})

	def sort_key(item: dict):
		return (item["skipped"] is not None, item["full_name"].lower())

	return {
		"users": sorted(users, key=sort_key),
		"excluded": sorted(
			({**entry(user_id), "excluded": EXCLUDED_TECHNICIAN} for user_id in excluded_ids),
			key=lambda item: item["full_name"].lower(),
		),
	}


def get_ticket_chat_auto_add_users() -> dict:
	"""`get_auto_add_candidates` for the saved settings."""
	settings = frappe.get_single(SETTINGS_DOCTYPE)
	return get_auto_add_candidates(
		bool(settings.add_all_administrators),
		[row.user for row in settings.users_to_add_to_chat_channels],
	)


@frappe.whitelist(methods=["GET", "POST"])
def preview_auto_add_users(
	add_all_administrators: bool | int | str | None = None, users: list | str | None = None
) -> dict:
	"""Who a new ticket's chat would get, for the admin app's settings page.

	Pass `add_all_administrators` and `users` (a list of user ids) to preview unsaved changes;
	leave both out to preview the saved settings.
	"""
	frappe.has_permission(SETTINGS_DOCTYPE, "read", throw=True)
	if add_all_administrators is None and users is None:
		return get_ticket_chat_auto_add_users()
	return get_auto_add_candidates(_truthy(add_all_administrators), users)


def _truthy(value) -> bool:
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)
