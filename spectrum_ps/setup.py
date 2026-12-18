import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.utils import cint

from spectrum_ps.permissions import setup_roles_and_permissions
from spectrum_ps.spectrum_ps.doc_events.user import grant_companion_roles_to_system_managers

RAVEN_WORKSPACE_NAME = "Customer communications"
ITEM_GROUP_ROOT_NAME = "All Item Groups"
SALES_ORDER_SERIES = "TKT-.YYYY.MM.-.###"

# Core Notification.subject is a Data field (varchar 140 by default). Our
# Jinja subject templates in fixtures/notification.json are longer than that.
NOTIFICATION_SUBJECT_LENGTH = 500


def after_install():
	# Frappe runs after_install before it imports fixtures, so the column is
	# wide enough by the time fixtures/notification.json is loaded.
	setup_notification_subject_length()
	run_setup()


def before_migrate():
	# On migrate, fixtures sync before after_migrate runs, so this must happen
	# in before_migrate for the Notification fixtures to fit.
	setup_notification_subject_length()


def after_migrate():
	run_setup()


def run_setup():
	setup_roles_and_permissions()
	setup_raven_workspace()
	setup_item_group_root()
	setup_sales_order_naming()
	grant_companion_roles_to_system_managers()
	update_company_letter_head()


def setup_raven_workspace():
	"""Create the workspace that holds all ticket channels."""
	if not frappe.db.exists("DocType", "Raven Workspace"):
		return  # Raven not installed yet; the next migrate will retry

	if frappe.db.exists("Raven Workspace", {"workspace_name": RAVEN_WORKSPACE_NAME}):
		return

	frappe.get_doc(
		{
			"doctype": "Raven Workspace",
			"workspace_name": RAVEN_WORKSPACE_NAME,
			"type": "Public",  # ticket channels themselves stay Private
			"description": "Customer ticket chats",
		}
	).insert(ignore_permissions=True)


def setup_item_group_root():
	"""Ensure the root required by the Services Item Group fixture exists."""
	if not frappe.db.exists("DocType", "Item Group"):
		return

	if frappe.db.exists("Item Group", ITEM_GROUP_ROOT_NAME):
		return

	frappe.get_doc(
		{
			"doctype": "Item Group",
			"item_group_name": ITEM_GROUP_ROOT_NAME,
			"parent_item_group": "",
			"is_group": 1,
		}
	).insert(ignore_permissions=True)


def setup_sales_order_naming():
	"""Add our Sales Order series and make it the default."""
	if not frappe.db.exists("DocType", "Sales Order"):
		return

	naming_series = frappe.get_meta("Sales Order").get_field("naming_series")
	options = [option.strip() for option in (naming_series.options or "").splitlines() if option.strip()]
	options = [option for option in options if option != SALES_ORDER_SERIES]
	options.insert(0, SALES_ORDER_SERIES)

	make_property_setter("Sales Order", "naming_series", "options", "\n".join(options), "Text")
	make_property_setter("Sales Order", "naming_series", "default", SALES_ORDER_SERIES, "Text")
	frappe.clear_cache(doctype="Sales Order")


def setup_notification_subject_length():
	"""Widen Notification.subject so the app's Notification fixtures fit.

	A Property Setter alone only changes meta (and Frappe's length check); it
	does not alter the database column, so run updatedb as Customize Form does.
	A length already raised above ours (for example via Customize Form) is kept.
	"""
	current = frappe.db.get_value(
		"Property Setter",
		{"doc_type": "Notification", "field_name": "subject", "property": "length"},
		"value",
	)
	if cint(current) >= NOTIFICATION_SUBJECT_LENGTH:
		return

	make_property_setter(
		"Notification",
		"subject",
		"length",
		NOTIFICATION_SUBJECT_LENGTH,
		"Int",
		validate_fields_for_doctype=False,
	)
	frappe.clear_cache(doctype="Notification")
	frappe.db.updatedb("Notification")


def update_company_letter_head():
	letter_head_name = "Company Letterhead - Grey"

	html = """
	<div class="letter-head">
	<table class="letterhead-container" style="width: 100%">
		<tbody>
			<tr>
				<td class="logo-address">

					<!--<div class="company-name">{{ doc.company }}</div>-->

					<div class="logo" style="width: 100px;">
						<img src="{{ frappe.utils.get_url('/files/Spectrum PS Logo.jpeg') }}">
					</div>

					<div class="company-address">
						{% if doc.company_address %}
							{% set company_address = frappe.db.get_value(
								"Address", doc.company_address,
								["address_line1", "address_line2", "city", "state", "pincode", "country"],
								as_dict=True
							) %}
						{% elif doc.billing_address %}
							{% set company_address = frappe.db.get_value(
								"Address", doc.billing_address,
								["address_line1", "address_line2", "city", "state", "pincode", "country"],
								as_dict=True
							) %}
						{% endif %}

						{% if company_address %}
							{{ company_address.address_line1 or "" }}<br>
							{% if company_address.address_line2 %}
								{{ company_address.address_line2 }}<br>
							{% endif %}
							{{ company_address.city or "" }},
							{{ company_address.state or "" }}
							{{ company_address.pincode or "" }},
							{{ company_address.country or "" }}<br>
						{% endif %}
					</div>
				</td>

				<td style="vertical-align: top">
					<div style="text-align: right">
						<div class="invoice-title">{{ doc.doctype }}</div>
						<div class="invoice-number">{{ doc.name }}</div>
						<br>
					</div>

					<div style="text-align: left; float: right" class="other-details">
						{% set company_details = frappe.db.get_value(
							"Company", doc.company,
							["website", "email", "phone_no"],
							as_dict=True
						) %}

						{% if company_details.website %}
							<div>
								<span class="contact-title">{{ _("Website:") }}</span>
								<span class="contact-value">{{ company_details.website }}</span>
							</div>
						{% endif %}

						{% if company_details.email %}
							<div>
								<span class="contact-title">{{ _("Email:") }}</span>
								<span class="contact-value">{{ company_details.email }}</span>
							</div>
						{% endif %}

						{% if company_details.phone_no %}
							<div>
								<span class="contact-title">{{ _("Contact:") }}</span>
								<span class="contact-value">{{ company_details.phone_no }}</span>
							</div>
						{% endif %}
					</div>
				</td>
			</tr>
		</tbody>
	</table>
</div>
"""

	if frappe.db.exists("Letter Head", letter_head_name):
		letter_head = frappe.get_doc("Letter Head", letter_head_name)
	else:
		letter_head = frappe.new_doc("Letter Head")
		letter_head.letter_head_name = letter_head_name

	if letter_head.content != html:
		letter_head.content = html
		letter_head.is_default = 1

		# if letter_head.meta.has_field("letter_head_for"):
		# 	letter_head.letter_head_for = "Doctype"

		letter_head.save(ignore_permissions=True)
