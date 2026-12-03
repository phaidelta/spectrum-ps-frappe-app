CUSTOMER_WELCOME_MESSAGE = (
	"""Hello {customer_name}, your ticket {order_id} has been received by {company_name}."""
)

# Reply to the "Show more" button on the greeting. `{optional_lines}` holds the
# TICKET_DETAILS_*_LINE entries that apply, each starting with a newline.
TICKET_DETAILS_MESSAGE = """*Ticket {order_id}*
Status: {status}
Service requested: {service_type}
Location: {location}
Requested on: {requested_on}{optional_lines}

You can reply to this chat any time to message our team."""

TICKET_DETAILS_TECHNICIAN_LINE = "\nTechnician: {technician}"
TICKET_DETAILS_NOTES_LINE = "\nNotes: {notes}"
