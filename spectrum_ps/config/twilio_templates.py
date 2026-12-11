"""Twilio WhatsApp content templates (HX... Content SIDs), set per site in Spectrum PS Ticket Settings.

Each Twilio (sub-)account has its own template IDs, so they are not in the code. The constants below are
the settings' fieldnames; read the ID with `get_template_id`. A template left empty is not sent and an
error is logged, except the realtor versions, where an empty ID means realtors get the customer template.
"""

import frappe

from spectrum_ps.logger import log_error

TICKET_SETTINGS_DOCTYPE = "Spectrum PS Ticket Settings"

TEMPLATE_ORDER_GREETINGS = "twilio_template_order_greetings"
TEMPLATE_TECHNICIAN_ASSIGNMENT_ACCEPTED = "twilio_template_technician_assignment_accepted"
TEMPLATE_ORDER_COMPLETE = "twilio_template_order_complete"
TEMPLATE_SALES_INVOICE = "twilio_template_sales_invoice"
TEMPLATE_REACH_OUT_MESSAGE = "twilio_template_reach_out_message"
# Variables: customer_name, amount, order_id, payment_link
TEMPLATE_PAYMENT_RECEIVED = "twilio_template_payment_received"

# Realtor versions of the ticket notifications, worded for someone who is the realtor on a ticket rather
# than its customer. Variables: realtor_name, customer_name, order_id, plus the customer template's own.
# An empty ID makes realtors get the customer template instead.
TEMPLATE_REALTOR_ORDER_GREETINGS = "twilio_template_realtor_order_greetings"
TEMPLATE_REALTOR_TECHNICIAN_ASSIGNMENT_ACCEPTED = "twilio_template_realtor_technician_assignment_accepted"
TEMPLATE_REALTOR_ORDER_COMPLETE = "twilio_template_realtor_order_complete"

OPTIONAL_TEMPLATES = frozenset(
	{
		TEMPLATE_REALTOR_ORDER_GREETINGS,
		TEMPLATE_REALTOR_TECHNICIAN_ASSIGNMENT_ACCEPTED,
		TEMPLATE_REALTOR_ORDER_COMPLETE,
	}
)
"""Templates with a fallback: left empty, nothing is logged."""


def get_template_id(template: str, context: str | None = None, log_missing: bool = True) -> str:
	"""The Twilio Content SID set in Spectrum PS Ticket Settings for `template` (one of the constants above).

	Returns "" when it is not set; then, unless the template is optional or `log_missing` is off, an error
	is logged (with `context`, e.g. the document it was for) and the caller should skip sending.
	"""
	value = (frappe.db.get_single_value(TICKET_SETTINGS_DOCTYPE, template) or "").strip()
	if not value and log_missing and template not in OPTIONAL_TEMPLATES:
		label = frappe.get_meta(TICKET_SETTINGS_DOCTYPE).get_label(template)
		log_error(
			title=f"WhatsApp template not configured: {label}",
			message=f'Set "{label}" ({template}) in {TICKET_SETTINGS_DOCTYPE}; the WhatsApp message was not sent.'
			+ (f"\n{context}" if context else ""),
		)
	return value
