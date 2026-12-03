import frappe
from frappe import _

from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.context_managers import as_user

from .config.logic_config import CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES
from .exceptions import NonExistentCustomerError
from .logger import get_logger

logger = get_logger()


def normalize_whatsapp_number(value: str) -> str:
	value = (value or "").strip()
	if value.startswith("whatsapp:"):
		value = value[len("whatsapp:") :]
	return value


CUSTOMER_DOCTYPE = "Customer"
REALTOR_DOCTYPE = "Realtor"
PARTY_DOCTYPES = (CUSTOMER_DOCTYPE, REALTOR_DOCTYPE)

# Each party doctype keeps its display name, Raven Bot and active Sales Order in different fields
_PARTY_FIELDS = {
	CUSTOMER_DOCTYPE: frappe._dict(
		display_name="customer_name",
		raven_bot="custom_raven_bot",
		active_sales_order="custom_active_sales_order",
	),
	REALTOR_DOCTYPE: frappe._dict(
		display_name="realtor_name", raven_bot="raven_bot", active_sales_order="active_sales_order"
	),
}


def party_field(party_doctype: str, key: str) -> str:
	"""Field name of `key` (`display_name`, `raven_bot` or `active_sales_order`) on a party doctype."""
	return _PARTY_FIELDS[party_doctype][key]


def get_party_display_name(party) -> str:
	"""A Customer's `customer_name` or a Realtor's `realtor_name`, falling back to the document name."""
	return (party.get(party_field(party.doctype, "display_name")) or party.name).strip()


def get_party_raven_bot(party) -> str | None:
	return party.get(party_field(party.doctype, "raven_bot"))


def get_party_active_sales_order(party) -> str | None:
	return party.get(party_field(party.doctype, "active_sales_order"))


def get_party_role_label(party_doctype: str) -> str:
	"""How a party is labelled to the other parties and in ticket notes: `Customer` or `Realtor`."""
	return _("Customer") if party_doctype == CUSTOMER_DOCTYPE else _("Realtor")


def get_parties_by_whatsapp(mobile_number: str) -> list:
	"""Resolve a WhatsApp sender to the Customer and/or Realtor with that mobile number.

	The same person can be both a Customer and a Realtor; the Customer comes first.
	"""

	phone = normalize_whatsapp_number(mobile_number)
	variants = [phone, phone.lstrip("+")]
	if phone:
		variants.append(f"whatsapp:{phone}")
	variants = list(dict.fromkeys(variants))

	parties = []
	for party_doctype in PARTY_DOCTYPES:
		name = frappe.db.get_value(party_doctype, {"mobile_no": ["in", variants]}, "name")
		if name:
			parties.append(frappe.get_doc(party_doctype, name))

	if not parties:
		raise NonExistentCustomerError(
			_("Customer or Realtor with mobile number {0} does not exist").format(phone)
		)

	return parties


SALES_ORDER_LINKED_CUSTOMERS_DOCTYPE = "Sales Order Linked Customers"
SALES_ORDER_LINKED_CUSTOMERS_FIELD = "custom_other_linked_customers"
"""The Sales Order's realtors table. Each row links a Realtor and keeps the email used for that order."""
ACTIVE_SALES_ORDER_FIELDS = ["name", "customer", "custom_ticket_status", "custom_raven_channel"]


def _active_sales_order_filters():
	return {
		"docstatus": ["<", 2],
		"custom_ticket_status": ["not in", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES],
	}


def get_sales_order_realtors(sales_order) -> list[str]:
	"""Realtors linked to a Sales Order (`custom_other_linked_customers`), de-duplicated, in row order."""
	rows = sales_order.get(SALES_ORDER_LINKED_CUSTOMERS_FIELD) or []
	return [realtor for realtor in dict.fromkeys(row.get("link") for row in rows) if realtor]


def get_sales_order_realtor_emails(sales_order) -> dict[str, str]:
	"""Each linked realtor's email for this Sales Order (the row's `email_id`), by Realtor name."""
	emails = {}
	for row in sales_order.get(SALES_ORDER_LINKED_CUSTOMERS_FIELD) or []:
		if row.get("link") and row.get("email_id") and row.get("link") not in emails:
			emails[row.get("link")] = row.get("email_id")
	return emails


def get_sales_order_parties(sales_order) -> list[tuple[str, str]]:
	"""Everyone in a Sales Order's conversation, as `(doctype, name)`: its customer, then its realtors."""
	customer = sales_order.get("customer")
	return ([(CUSTOMER_DOCTYPE, customer)] if customer else []) + [
		(REALTOR_DOCTYPE, realtor) for realtor in get_sales_order_realtors(sales_order)
	]


def get_party_sales_order_names(party_doctype: str, party_name: str) -> list[str]:
	"""Names of Sales Orders the party is on: as its customer (a Customer) or a linked realtor (a Realtor)."""
	if party_doctype == CUSTOMER_DOCTYPE:
		return frappe.get_all("Sales Order", filters={"customer": party_name}, pluck="name")

	return list(
		dict.fromkeys(
			frappe.get_all(
				SALES_ORDER_LINKED_CUSTOMERS_DOCTYPE,
				filters={
					"link": party_name,
					"parenttype": "Sales Order",
					"parentfield": SALES_ORDER_LINKED_CUSTOMERS_FIELD,
				},
				pluck="parent",
			)
		)
	)


def is_sales_order_party(party_doctype: str, party_name: str, sales_order_name: str) -> bool:
	if party_doctype == CUSTOMER_DOCTYPE:
		return frappe.db.get_value("Sales Order", sales_order_name, "customer") == party_name

	return bool(
		frappe.db.exists(
			SALES_ORDER_LINKED_CUSTOMERS_DOCTYPE,
			{
				"link": party_name,
				"parent": sales_order_name,
				"parenttype": "Sales Order",
				"parentfield": SALES_ORDER_LINKED_CUSTOMERS_FIELD,
			},
		)
	)


def set_active_sales_order(party, sales_order_name: str | None):
	"""Point a Customer's or Realtor's WhatsApp replies at a Sales Order (or at none)."""
	field = party_field(party.doctype, "active_sales_order")
	if party.get(field) == sales_order_name:
		return

	setattr(party, field, sales_order_name)
	with as_user(SYSTEM_MANAGER_USER):
		party.save(ignore_permissions=True)


def get_active_sales_order_for_party(party):
	"""Return the Sales Order a Customer's or Realtor's WhatsApp messages belong to.

	Their active Sales Order wins when it is still active and they are still a party to it.
	Otherwise the most recently modified active Sales Order they are a party to is chosen and saved
	as their active order.
	"""

	logger.info("%s `%s` Sales Order mapping search..." % (party.doctype, party.name))

	active_so_name = get_party_active_sales_order(party)
	if active_so_name:
		logger.info("Trying to find if the party has any active Sales Orders")
		active_so = frappe.db.get_value(
			"Sales Order",
			{"name": active_so_name, **_active_sales_order_filters()},
			ACTIVE_SALES_ORDER_FIELDS,
			as_dict=True,
		)
		if active_so is not None and is_sales_order_party(party.doctype, party.name, active_so.name):
			return active_so

		logger.info("Linked Sales Order `%s` is no longer active for this party" % active_so_name)
	else:
		logger.info("%s document doesn't have a linked Sales Order" % party.doctype)

	# No active ticket, or it is no longer valid. So find a Sales Order they are a party to.
	party_orders = get_party_sales_order_names(party.doctype, party.name)
	orders = (
		frappe.get_all(
			"Sales Order",
			filters={"name": ["in", party_orders], **_active_sales_order_filters()},
			fields=ACTIVE_SALES_ORDER_FIELDS,
			order_by="modified desc",
			limit=2,  # Only used to warn when there is more than one candidate
		)
		if party_orders
		else []
	)

	if not orders:
		set_active_sales_order(party, None)
		return

	if len(orders) > 1:
		logger.warning(
			"%s %s has multiple active Sales Orders, choosing the most recent: %s",
			party.doctype,
			party.name,
			", ".join(order.name for order in orders),
		)

	chosen_so = orders[0]
	set_active_sales_order(party, chosen_so.name)
	return chosen_so


def get_sales_order_by_raven_channel(channel_id: str):
	"""Resolve a Raven Channel to its active Sales Order."""
	if not channel_id:
		return None

	orders = frappe.get_all(
		"Sales Order",
		filters={
			"custom_raven_channel": channel_id,
			"custom_ticket_status": ["not in", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES],
			"docstatus": ["<", 2],
		},
		fields=["name", "customer", "custom_ticket_status", "custom_raven_channel"],
		limit=1,
	)
	return orders[0] if orders else None


def get_inactive_sales_order_by_raven_channel(channel_id: str):
	"""A Raven Channel's Sales Order when that ticket is inactive (cancelled, or Closed/Cancelled status).

	Returns a dict with `name`, `custom_ticket_status` and `docstatus`, or None when the channel has no
	Sales Order or its ticket is active.
	"""
	if not channel_id:
		return None

	order = frappe.db.get_value(
		"Sales Order",
		{"custom_raven_channel": channel_id},
		["name", "custom_ticket_status", "docstatus"],
		as_dict=True,
		order_by="creation desc",
	)
	if not order:
		return None
	if order.docstatus == 2 or order.custom_ticket_status in CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES:
		return order
	return None
