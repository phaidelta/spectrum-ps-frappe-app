import os
import frappe
from frappe.utils import get_url, get_url_to_form

def get_technician_app_url(doc):
    frappe.logger().info("Fetching Technician redirect url")
    return "/technician-redirect"



def set_technician_redirect_link(doc, method=None):
    if doc.document_type != "Sales Order" or doc.type != "Assignment":
        return
    if not doc.for_user or "Technician" not in frappe.get_roles(doc.for_user):
        return

    # default_form_url = get_url_to_form(doc.document_type, doc.document_name)
    # site_url = get_url().rstrip("/")
    # current_link = (doc.link or "").strip()

    # is_frappe_url =(
    #     not current_link
    #     or current_link == default_form_url
    #     or current_link.startswith(f"{site_url}/app")
    #     or current_link.startswith("/app")
    # )

    # if is_frappe_url:

    doc.link = get_technician_app_url(doc)
    frappe.logger().info("document link url is updated to technician redirect")
