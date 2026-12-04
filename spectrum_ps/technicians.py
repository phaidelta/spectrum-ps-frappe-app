"""Who is a technician: a user with the Technician role.

The role alone decides it. The Technician record (DocType row) only holds the technician's details:
taking the role away makes the user a non-technician even though their record stays.

Every technician should still have a record (the User hook creates one when the role is given, see
`doc_events.user.check_and_add_role`). A technician without one is still a technician here, and a
warning is logged so the missing record can be created.
"""

import frappe

TECHNICIAN_ROLE = "Technician"
TECHNICIAN_DOCTYPE = "Technician"


def technician_user_ids(user_ids) -> set[str]:
	"""Which of these users are technicians (have the Technician role)."""
	user_ids = [user_id for user_id in dict.fromkeys(user_ids or []) if user_id]
	if not user_ids:
		return set()
	technicians = set(
		frappe.get_all(
			"Has Role",
			filters={"parenttype": "User", "parent": ["in", user_ids], "role": TECHNICIAN_ROLE},
			pluck="parent",
		)
	)
	_warn_missing_records(technicians)
	return technicians


def is_technician(user_id: str | None) -> bool:
	"""Whether the user has the Technician role."""
	return bool(user_id) and user_id in technician_user_ids([user_id])


def _warn_missing_records(technicians: set[str]) -> None:
	if not technicians:
		return
	with_record = set(
		frappe.get_all(TECHNICIAN_DOCTYPE, filters={"user": ["in", sorted(technicians)]}, pluck="user")
	)
	missing = sorted(technicians - with_record)
	if missing:
		frappe.logger("spectrum_ps").warning(
			"Users with the %s role have no %s record (save the User to create it): %s",
			TECHNICIAN_ROLE,
			TECHNICIAN_DOCTYPE,
			", ".join(missing),
		)
