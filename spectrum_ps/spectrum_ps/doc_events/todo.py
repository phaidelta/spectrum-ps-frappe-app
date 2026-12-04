import frappe
from frappe import _

from spectrum_ps.config import (
	TICKET_AUTO_CHANGE_TO_ASSIGNED_WHEN_TECHNICIAN_ASSIGNED_ONLY_IF_CURRENTLY,
)
from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.config.logic_config import TECHNICIAN_INACTIVE_TICKET_STATES
from spectrum_ps.context_managers import as_user
from spectrum_ps.logger import log_error


def add_assigned_user(doc, method=None):
	if doc.reference_type != "Sales Order" or not doc.allocated_to:
		return

	assigned_to = doc.allocated_to

	frappe.log(f"Adding ToDo assignee `{assigned_to}` to Sales Order Raven Channel")

	if not frappe.db.exists("Raven User", assigned_to):
		frappe.log(f"Assigned user `{assigned_to}` is not a Raven User")
		frappe.throw(_("Assigned user {0} must have a Raven User before assignment.").format(assigned_to))

	user = frappe.get_cached_doc("Raven User", assigned_to)

	if not doc.reference_name or not frappe.db.exists("Sales Order", doc.reference_name):
		frappe.log(f"ToDo `{doc.name}` references missing Sales Order `{doc.reference_name}`")
		frappe.throw(_("ToDo {0} references a missing Sales Order.").format(doc.name))

	# Always fetch the latest ticket status directly from the database.
	ticket_status = frappe.db.get_value(
		"Sales Order",
		doc.reference_name,
		"custom_ticket_status",
	)

	# Do not re-add technicians to inactive Sales Order channels.
	if ticket_status in TECHNICIAN_INACTIVE_TICKET_STATES:
		frappe.logger("spectrum_ps").warning(
			"Skipping technician %s addition to Raven channel: Sales Order %s has inactive status %s",
			assigned_to,
			doc.reference_name,
			ticket_status,
		)
		return

	sales_order = frappe.get_cached_doc("Sales Order", doc.reference_name)

	# TODO: Prevent multiple technicians from being assigned
	# to the same Sales Order.

	if not sales_order.customer:
		frappe.log(f"Sales Order `{sales_order.name}` has no Customer linked")
		frappe.throw(_("Sales Order {0} must have a Customer linked.").format(sales_order.name))

	if not sales_order.custom_raven_channel:
		frappe.log(f"Sales Order `{sales_order.name}` has no Raven Channel linked")
		frappe.throw(_("Sales Order {0} has no Raven Channel linked.").format(sales_order.name))

	if (
		sales_order.custom_ticket_status
		in TICKET_AUTO_CHANGE_TO_ASSIGNED_WHEN_TECHNICIAN_ASSIGNED_ONLY_IF_CURRENTLY
	):
		frappe.log(f"Updating Sales Order `{sales_order.name}` ticket status to Assigned")
		sales_order.custom_ticket_status = "Assigned"

		with as_user(SYSTEM_MANAGER_USER):
			sales_order.save(ignore_permissions=True)

	with as_user(SYSTEM_MANAGER_USER):
		try:
			frappe.call(
				"raven.api.raven_channel_member.add_channel_members",
				channel_id=sales_order.custom_raven_channel,
				members=[assigned_to],
			)

			frappe.log(f"Added Raven User `{user.name}` to Channel `{sales_order.custom_raven_channel}`")

		except frappe.exceptions.DuplicateEntryError:
			frappe.log(
				f"Raven User `{user.name}` was already present in Channel "
				f"`{sales_order.custom_raven_channel}`"
			)


def is_system_manager(user: str) -> bool:
	"""System Managers stay in ticket chats when unassigned, even if they also work as technicians."""
	return bool(
		frappe.db.exists(
			"Has Role",
			{"parent": user, "role": "System Manager", "parenttype": "User"},
		)
	)


def remove_assigned_user(doc, method=None):
	if doc.reference_type != "Sales Order" or not doc.allocated_to:
		return

	assigned_to = doc.allocated_to

	if is_system_manager(assigned_to):
		frappe.log(f"Keeping System Manager `{assigned_to}` in Sales Order Raven Channel")
		return

	frappe.log(f"Removing ToDo assignee `{assigned_to}` from Sales Order Raven Channel")

	if not frappe.db.exists("Raven User", assigned_to):
		frappe.log(f"Assigned user `{assigned_to}` is not a Raven User; nothing to remove")
		return

	user = frappe.get_cached_doc("Raven User", assigned_to)

	if not doc.reference_name or not frappe.db.exists("Sales Order", doc.reference_name):
		frappe.log(f"ToDo `{doc.name}` references missing Sales Order `{doc.reference_name}`")
		frappe.throw(_("ToDo {0} references a missing Sales Order.").format(doc.name))

	sales_order = frappe.get_cached_doc(doc.reference_type, doc.reference_name)

	if not sales_order.custom_raven_channel:
		frappe.log(f"Sales Order `{sales_order.name}` has no Raven Channel linked; nothing to remove")
		return

	channel_id = sales_order.custom_raven_channel

	# The assignee may already be out of the chat: technicians are removed when the
	# ticket reaches Completed/Paid/Closed/Cancelled while their ToDo stays open, and
	# staff can remove people from the chat's member dialog. Raven throws for a
	# non-member, which would block unassigning (and the status change around it).
	if not frappe.db.exists("Raven Channel Member", {"channel_id": channel_id, "user_id": assigned_to}):
		frappe.log(f"Raven User `{user.name}` is not in Channel `{channel_id}`; nothing to remove")
		return

	try:
		with as_user(SYSTEM_MANAGER_USER):
			# nosemgrep: frappe-semgrep-rules.rules.security.frappe-codeinjection-eval
			frappe.call(
				"raven.api.raven_channel_member.remove_channel_member",
				user_id=assigned_to,
				channel_id=channel_id,
			)
		frappe.log(f"Removed Raven User `{user.name}` from Channel `{channel_id}`")
	except Exception:
		# Leaving the chat is a side effect of unassigning; never let it fail the ToDo save.
		frappe.clear_last_message()
		log_error(
			title=f"Failed removing {assigned_to} from channel {channel_id}",
			message=frappe.get_traceback(),
			reference_doctype="ToDo",
			reference_name=doc.name,
		)


def remove_assigned_user_on_cancel(doc, method=None):
	if doc.status == "Cancelled":
		remove_assigned_user(doc, method)


def remove_assigned_user_on_trash(doc, method=None):
	if doc.status != "Cancelled":
		remove_assigned_user(doc, method)
