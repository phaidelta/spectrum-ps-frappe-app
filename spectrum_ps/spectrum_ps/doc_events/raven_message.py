import html
import re

import frappe
from frappe import _

from spectrum_ps.config.action_users import SYSTEM_MANAGER_USER
from spectrum_ps.config.twilio_templates import TEMPLATE_REACH_OUT_MESSAGE
from spectrum_ps.context_managers import as_user
from spectrum_ps.integrations.twilio import send_whatsapp_message, send_whatsapp_template_message
from spectrum_ps.logger import get_logger
from spectrum_ps.messaging import (
	get_sales_order_by_raven_channel,
	get_sales_order_realtors,
	set_active_sales_order,
)

logger = get_logger()

_TAG_RE = re.compile(r"<[^>]*>")


def _clean(value: str) -> str:
	"""Raven stores message text as HTML; strip it down to plain text."""
	return html.unescape(_TAG_RE.sub("", value or "")).strip()


def _get_sales_order_and_recipients(doc):
	"""Resolve a Raven channel to its Sales Order, the order's customer, and its linked realtors.

	Staff can only message the customer in their active Sales Order's channel. Realtors usually have
	several open tickets, so they are not blocked here; see `send_outbound_whatsapp`.
	"""
	sales_order = get_sales_order_by_raven_channel(doc.channel_id)
	if not sales_order:
		return None, None, []

	customer = frappe.get_doc("Customer", sales_order.customer)
	active_sales_order = customer.custom_active_sales_order
	if active_sales_order and active_sales_order != sales_order.name:
		frappe.throw(
			_("Cannot send a message in Sales Order {0}; Customer {1} has active Sales Order {2}.").format(
				sales_order.name, customer.name, active_sales_order
			)
		)

	realtors = [
		frappe.get_doc("Customer", realtor)
		for realtor in get_sales_order_realtors(frappe.get_doc("Sales Order", sales_order.name))
	]

	return sales_order, customer, realtors


def validate_outbound_whatsapp(doc, method=None):
	"""Prevent messages in a non-active Sales Order channel from being created."""
	if frappe.flags.get("in_whatsapp_webhook"):
		return
	if doc.get("is_bot_message") or doc.get("bot"):
		return
	if doc.get("message_type") not in (None, "Text"):
		return
	if not doc.channel_id or not _clean(doc.get("text")):
		return

	_get_sales_order_and_recipients(doc)


def send_outbound_whatsapp(doc, method=None):
	"""Raven Message after_insert: forward admin/technician messages to the customer's and realtors' WhatsApp."""

	# Loop guards: never send back anything that came from WhatsApp
	if frappe.flags.get("in_whatsapp_webhook"):
		return
	if doc.get("is_bot_message") or doc.get("bot"):
		return
	if doc.get("message_type") not in (None, "Text"):
		return

	body = _clean(doc.get("text"))
	if not doc.channel_id or not body:
		return

	sales_order, customer, realtors = _get_sales_order_and_recipients(doc)
	if not sales_order:
		return  # not a Sales Order channel, ignore

	sender = frappe.get_doc("User", doc.owner)
	sender_name = (sender.first_name or sender.full_name or sender.name).strip()
	body_ = "*{sender}*:\n{body}".format(sender=sender_name, body=body)

	template = {
		"content_sid": TEMPLATE_REACH_OUT_MESSAGE,
		"content_variables": {
			"agent_name": sender_name,
			"agent_message": body,
		},
	}

	# The customer only gets here when this is (or can become) their active Sales Order.
	# A realtor's replies go to whichever ticket last messaged them, so this becomes their active one.
	recipients = [customer, *realtors]
	for recipient in recipients:
		if recipient.custom_active_sales_order != sales_order.name:
			set_active_sales_order(recipient, sales_order.name)

		# Send in a background job so Raven stays fast and a Twilio error
		# can never roll back the admin's message.
		frappe.enqueue(
			"spectrum_ps.spectrum_ps.doc_events.raven_message.deliver_to_whatsapp",
			queue="short",
			enqueue_after_commit=True,
			message_id=doc.name,
			sales_order=sales_order.name,
			customer=recipient.name,
			body=body_,
			template=template,
		)


def deliver_template_message_to_whatsapp(
	template_id, customer, content_variables, sales_order, message_id, **kwargs
):
	"""Background job: send an approved WhatsApp template through Twilio."""

	if not template_id:
		frappe.log_error(
			title="WhatsApp template: no template id passed",
			message=f"Customer: {customer}\nSale Order: {sales_order}",
		)
		return

	if not customer:
		frappe.log_error(
			title="WhatsApp template: no customer passed",
			message=f"Template: {template_id}\n Sales Order: {sales_order}",
		)
		return

	# TODO need to add technician to teh key?
	key = f"spectrum_ps:template_out:{sales_order or customer}:{customer}:{template_id}:{message_id}"
	if frappe.cache.get_value(key):
		return  # already delivered

	mobile = (frappe.db.get_value("Customer", customer, "mobile_no") or "").strip()

	if not mobile:
		frappe.log_error(
			title="WhatsApp template: customer has no mobile_no",
			message=f"Customer: {customer}\nSales Order: {sales_order}\nTemplate:{template_id}",
		)
		return

	logger.info(f"Sending WhatsApp template {template_id} to customer {customer} with mobile no. {mobile}")

	try:
		sid = send_whatsapp_template_message(
			to=mobile, content_sid=template_id, content_variables=content_variables
		)
	except Exception:
		frappe.log_error(title=f"WhatsApp template failed: {template_id}", message=frappe.get_traceback())
		return

	frappe.cache.set_value(key, sid, expires_in_sec=86400)


def deliver_to_whatsapp(
	message_id,
	sales_order,
	customer,
	body: str | None = None,
	template: dict | None = None,
):
	"""Background job: send the message through Twilio."""

	key = f"spectrum_ps:raven_out:{message_id}:{customer}"
	if frappe.cache.get_value(key):
		return  # already delivered

	mobile = (frappe.db.get_value("Customer", customer, "mobile_no") or "").strip()

	if not mobile:
		frappe.log_error(
			title="Raven → WhatsApp: customer has no mobile_no",
			message=f"Customer: {customer}\nSales Order: {sales_order}",
		)
		return

	logger.info(f"Sending WhatsApp message to customer {customer} with mobile no. {mobile}")

	try:
		sid = send_whatsapp_message(
			to=mobile,
			body=body,
			template=template,
		)
	except Exception:
		frappe.log_error(
			title="Raven → WhatsApp failed",
			message=frappe.get_traceback(),
		)
		return

	frappe.cache.set_value(key, sid, expires_in_sec=86400)
