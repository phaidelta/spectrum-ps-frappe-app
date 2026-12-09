TICKET_AUTO_CHANGE_TO_ASSIGNED_WHEN_TECHNICIAN_ASSIGNED_ONLY_IF_CURRENTLY = [
	"New",
	"Reopened",
]
# A Paid ticket stays open for conversation: customers often still write after paying. An admin
# closes it (Paid -> Closed) once the customer agrees, and that ends the conversation.
TICKET_STATUS_CLOSED = "Closed"
INACTIVE_TICKET_STATUSES = ["Cancelled", TICKET_STATUS_CLOSED]
# Tickets in these statuses are inactive chats: never anyone's active ticket, and staff messages in
# their channel are not sent to WhatsApp
CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES = ["Cancelled", TICKET_STATUS_CLOSED]
TECHNICIAN_INACTIVE_TICKET_STATES = ["Cancelled", "Completed", "Paid", TICKET_STATUS_CLOSED]
KEEP_ACTIVE_TICKET_AS_ACTIVE_ON_NEW_TICKET = False
# ERPNext gives System Manager no rights on business doctypes (Item Price, Item, Sales Invoice
# cancel, ...). Users with System Manager also get these, so admins can do everything the admin UI
# offers. Only the first user made by the setup wizard gets every role automatically.
SYSTEM_MANAGER_COMPANION_ROLES = [
	"Sales Manager",
	"Sales Master Manager",
	"Item Manager",
	"Accounts Manager",
	"Stock Manager",
]
# Who may add or remove staff and technicians in a ticket's chat (admin app, conversation details).
# Technicians can write Sales Orders, so Sales Order permission alone is not enough.
MANAGE_TICKET_CHAT_MEMBERS_ROLES = ["System Manager", "Sales Manager"]
# Who may add themselves to a ticket's chat they are not in (admin app, banner above the message box).
JOIN_TICKET_CHAT_ROLES = ["System Manager"]
