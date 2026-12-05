"""Move a ticket to `Paid` once it is paid for and its workflow allows it.

The `Track status` workflow only allows `Completed -> Paid` (action `Payment`). A ticket is paid
for when a submitted Payment Entry is linked to it and none of its invoices has anything left to
pay. That can happen before the ticket is `Completed`, so this is checked both when a Payment
Entry is submitted and when the ticket moves to `Completed`. An admin can still apply `Payment`
by hand at any time the workflow allows it.
"""

import frappe
from frappe import _
from frappe.model.workflow import apply_workflow
from frappe.utils import flt, now_datetime

from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.context_managers import as_user
from spectrum_ps.logger import log_error
from spectrum_ps.utils import post_ticket_system_message

TICKET_STATUS_FIELD = "custom_ticket_status"
STATUS_BEFORE_PAID = "Completed"
STATUS_PAID = "Paid"
PAYMENT_WORKFLOW_ACTION = "Payment"


def on_payment_entry_submit(doc, method=None):
	"""Payment Entry submitted: check each ticket it pays for, once the payment is committed."""
	if doc.payment_type != "Receive" or doc.party_type != "Customer":
		return

	for sales_order in get_payment_sales_orders(doc):
		_enqueue_check(sales_order)


def on_sales_order_update(doc, method=None):
	"""Ticket moved to `Completed`: a payment may already be in, so check it."""
	if doc.get(TICKET_STATUS_FIELD) != STATUS_BEFORE_PAID:
		return

	before = doc.get_doc_before_save()
	if before and before.get(TICKET_STATUS_FIELD) == STATUS_BEFORE_PAID:
		return

	_enqueue_check(doc.name)


def stamp_paid_on(doc, method=None):
	"""Record when the ticket moved to `Paid`, for the `Sales Order Paid Aging` notification.

	Runs before the ticket is saved, so the time is stored with the status change. Set again each
	time the ticket enters `Paid`; kept as history once it moves on.
	"""
	if doc.get(TICKET_STATUS_FIELD) != STATUS_PAID:
		return

	before = doc.get_doc_before_save()
	if before and before.get(TICKET_STATUS_FIELD) == STATUS_PAID and doc.get("custom_paid_on"):
		return

	doc.custom_paid_on = now_datetime()


def get_payment_sales_orders(doc) -> list[str]:
	"""Tickets a Payment Entry is for: Sales Orders it references, directly or through an invoice."""
	sales_orders = []
	for row in doc.get("references") or []:
		if not row.reference_name:
			continue

		if row.reference_doctype == "Sales Order":
			names = [row.reference_name]
		elif row.reference_doctype == "Sales Invoice":
			names = frappe.get_all(
				"Sales Invoice Item",
				filters={"parent": row.reference_name, "sales_order": ["is", "set"]},
				pluck="sales_order",
				distinct=True,
			)
		else:
			continue

		sales_orders.extend(name for name in names if name not in sales_orders)

	return sales_orders


def _enqueue_check(sales_order: str):
	frappe.enqueue(
		"spectrum_ps.spectrum_ps.doc_events.ticket_payment.move_ticket_to_paid_if_ready",
		sales_order=sales_order,
		enqueue_after_commit=True,
	)


def has_submitted_payment(sales_order: str) -> bool:
	"""A submitted Payment Entry references the ticket or one of its invoices."""
	references = [("Sales Order", sales_order)] + [
		("Sales Invoice", invoice) for invoice in _get_ticket_invoices(sales_order)
	]
	for reference_doctype, reference_name in references:
		if frappe.db.exists(
			"Payment Entry Reference",
			{
				"parenttype": "Payment Entry",
				"reference_doctype": reference_doctype,
				"reference_name": reference_name,
				"docstatus": 1,
			},
		):
			return True
	return False


def is_ticket_fully_paid(sales_order: str) -> bool:
	"""The ticket has a submitted invoice, and no submitted invoice has an amount left to pay."""
	invoices = _get_ticket_invoices(sales_order)
	if not invoices:
		return False

	outstanding = frappe.get_all(
		"Sales Invoice", filters={"name": ["in", invoices]}, pluck="outstanding_amount"
	)
	return all(flt(amount, 2) <= 0 for amount in outstanding)


def _get_ticket_invoices(sales_order: str) -> list[str]:
	"""Submitted, non-return Sales Invoices billing the ticket."""
	invoices = frappe.get_all(
		"Sales Invoice Item",
		filters={"sales_order": sales_order, "parenttype": "Sales Invoice", "docstatus": 1},
		pluck="parent",
		distinct=True,
	)
	if not invoices:
		return []

	return frappe.get_all(
		"Sales Invoice", filters={"name": ["in", invoices], "docstatus": 1, "is_return": 0}, pluck="name"
	)


def move_ticket_to_paid_if_ready(sales_order: str) -> bool:
	"""Apply the `Payment` workflow action if the ticket is `Completed` and paid for.

	Background job; safe to run any number of times. Returns whether the ticket was moved.
	"""
	status = frappe.db.get_value("Sales Order", sales_order, TICKET_STATUS_FIELD)
	if status != STATUS_BEFORE_PAID:
		# Not allowed yet (or already Paid): moving to Completed later checks again
		return False

	if not has_submitted_payment(sales_order) or not is_ticket_fully_paid(sales_order):
		return False

	try:
		with as_user(SYSTEM_MANAGER_USER):
			apply_workflow(frappe.get_doc("Sales Order", sales_order), PAYMENT_WORKFLOW_ACTION)
	except Exception:
		log_error(
			title="Could not move ticket to Paid",
			message=f"Sales Order: {sales_order}\n{frappe.get_traceback()}",
		)
		return False

	post_ticket_system_message(
		sales_order,
		_("Ticket moved to Paid: payment received in full."),
		event="ticket_paid",
	)
	return True
