import frappe

from spectrum_ps.config.logic_config import SYSTEM_MANAGER_COMPANION_ROLES

SYSTEM_MANAGER_ROLE = "System Manager"


def get_missing_companion_roles(user_roles) -> list[str]:
	"""Companion roles a System Manager lacks (only roles that exist on this site)."""
	if SYSTEM_MANAGER_ROLE not in user_roles:
		return []

	missing = [role for role in SYSTEM_MANAGER_COMPANION_ROLES if role not in user_roles]
	if not missing:
		return []
	return frappe.get_all("Role", filters={"name": ["in", missing]}, pluck="name", order_by="name")


def add_system_manager_companion_roles(user):
	"""Give a System Manager the ERPNext manager roles they need. Returns the roles added."""
	missing = get_missing_companion_roles({r.role for r in user.roles})
	if missing:
		user.add_roles(*missing)
	return missing


def grant_companion_roles_to_system_managers():
	"""Setup: give existing System Managers the companion roles. Safe to run repeatedly."""
	users = frappe.get_all(
		"Has Role",
		filters={
			"role": SYSTEM_MANAGER_ROLE,
			"parenttype": "User",
			"parent": ["not in", ["Administrator", "Guest"]],
		},
		pluck="parent",
		distinct=True,
	)
	for user in users:
		add_system_manager_companion_roles(frappe.get_doc("User", user))


def check_and_add_role(doc, method):
	target_role = "Raven User"
	spectrum_user_role = "Spectrum PS User"
	technician_role = "Technician"

	user_roles = [r.role for r in doc.roles]
	if spectrum_user_role in user_roles and target_role not in user_roles:
		doc.add_roles(target_role)
		frappe.msgprint(
			f"Role '{target_role}' was added automatically because '{spectrum_user_role}' is present.",
			alert=True,
		)

	added = add_system_manager_companion_roles(doc)
	if added:
		frappe.msgprint(
			f"Roles {', '.join(added)} were added automatically because '{SYSTEM_MANAGER_ROLE}' is present.",
			alert=True,
		)

	if technician_role in user_roles and not frappe.db.exists("Technician", {"user": doc.name}):
		frappe.get_doc(
			{
				"doctype": "Technician",
				"user": doc.name,
				"technician_name": doc.full_name or doc.name,
			}
		).insert(ignore_permissions=True)
