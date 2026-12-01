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


def get_customer_by_whatsapp(mobile_number: str):
	"""Resolve a WhatsApp sender to a Frappe Customer."""

	phone = normalize_whatsapp_number(mobile_number)
	variants = [phone, phone.lstrip("+")]
	if phone:
		variants.append(f"whatsapp:{phone}")

	name = frappe.db.get_value(
		"Customer",
		{"mobile_no": ["in", list(dict.fromkeys(variants))]},
		"name",
	)
	if not name:
		raise NonExistentCustomerError(_("Customer with mobile number {0} does not exist").format(phone))

	return frappe.get_doc("Customer", name)


SALES_ORDER_LINKED_CUSTOMERS_DOCTYPE = "Sales Order Linked Customers"
SALES_ORDER_LINKED_CUSTOMERS_FIELD = "custom_other_linked_customers"
ACTIVE_SALES_ORDER_FIELDS = ["name", "customer", "custom_ticket_status", "custom_raven_channel"]


def _active_sales_order_filters():
	return {
		"docstatus": ["<", 2],
		"custom_ticket_status": ["not in", CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES],
	}


def get_sales_order_realtors(sales_order) -> list[str]:
	"""Customers linked to a Sales Order as realtors (`custom_other_linked_customers`), de-duplicated.

	The Sales Order's own customer is never returned as a realtor.
	"""
	rows = sales_order.get(SALES_ORDER_LINKED_CUSTOMERS_FIELD) or []
	realtors = (row.get("link") for row in rows)
	return [
		realtor for realtor in dict.fromkeys(realtors) if realtor and realtor != sales_order.get("customer")
	]


def get_sales_order_parties(sales_order) -> list[str]:
	"""Everyone who talks to us about a Sales Order over WhatsApp: its customer, then its realtors."""
	customer = sales_order.get("customer")
	return ([customer] if customer else []) + get_sales_order_realtors(sales_order)


def get_party_sales_order_names(customer_name: str) -> list[str]:
	"""Names of Sales Orders where the customer is either the order's customer or a linked realtor."""
	as_customer = frappe.get_all("Sales Order", filters={"customer": customer_name}, pluck="name")
	as_realtor = frappe.get_all(
		SALES_ORDER_LINKED_CUSTOMERS_DOCTYPE,
		filters={
			"link": customer_name,
			"parenttype": "Sales Order",
			"parentfield": SALES_ORDER_LINKED_CUSTOMERS_FIELD,
		},
		pluck="parent",
	)
	return list(dict.fromkeys(as_customer + as_realtor))


def is_sales_order_party(customer_name: str, sales_order_name: str) -> bool:
	if frappe.db.get_value("Sales Order", sales_order_name, "customer") == customer_name:
		return True

	return bool(
		frappe.db.exists(
			SALES_ORDER_LINKED_CUSTOMERS_DOCTYPE,
			{
				"link": customer_name,
				"parent": sales_order_name,
				"parenttype": "Sales Order",
				"parentfield": SALES_ORDER_LINKED_CUSTOMERS_FIELD,
			},
		)
	)


def set_active_sales_order(customer, sales_order_name: str | None):
	if customer.custom_active_sales_order == sales_order_name:
		return

	customer.custom_active_sales_order = sales_order_name
	with as_user(SYSTEM_MANAGER_USER):
		customer.save(ignore_permissions=True)


def get_active_sales_order_for_customer(customer):
	"""Return the Sales Order a customer's WhatsApp messages belong to.

	The customer can be the Sales Order's own customer or one of its linked realtors. Their
	`custom_active_sales_order` wins when it is still active and they are still a party to it.
	Otherwise the most recently modified active Sales Order they are a party to is chosen and saved
	as their active order.
	"""

	logger.info("Customer `%s` Sales Order mapping search..." % customer.name)

	active_so_name = customer.custom_active_sales_order
	if active_so_name:
		logger.info("Trying to find if customer has any active Sales Orders")
		active_so = frappe.db.get_value(
			"Sales Order",
			{"name": active_so_name, **_active_sales_order_filters()},
			ACTIVE_SALES_ORDER_FIELDS,
			as_dict=True,
		)
		if active_so is not None and is_sales_order_party(customer.name, active_so.name):
			return active_so

		logger.info("Linked Sales Order `%s` is no longer active for this customer" % active_so_name)
	else:
		logger.info("Customer document doesn't have a linked Sales Order")

	# Customer has no active ticket, or it is no longer valid. So find a Sales Order they are a party to.
	party_orders = get_party_sales_order_names(customer.name)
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
		set_active_sales_order(customer, None)
		return

	if len(orders) > 1:
		logger.warning(
			"Customer %s has multiple active Sales Orders, choosing the most recent: %s",
			customer.name,
			", ".join(order.name for order in orders),
		)

	chosen_so = orders[0]
	set_active_sales_order(customer, chosen_so.name)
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
