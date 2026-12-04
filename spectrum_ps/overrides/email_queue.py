"""Add the send error to Frappe's "Failed to send email" alert.

When an Email Queue send fails for the last time, Frappe's SendMailContext.__exit__
inserts a Notification Log (type Alert, document_type "Email Queue") through
notify_failed_email(), and only afterwards writes status "Error" and the traceback
with EmailQueue.update_status() -> update_db(), which uses frappe.db.set_value. So the
alert is inserted before the error exists on the queue, and no doc_events fire for the
error write. update_db is the one call that sees both, so this class is registered
through extend_doctype_class and wraps it; Frappe puts it ahead of EmailQueue in the MRO.
"""

import re

import frappe
from frappe.utils import strip_html_tags

from spectrum_ps.logger import log_error

ERROR_LABEL = "Error:"
MAX_ERROR_LENGTH = 300

# The final traceback line is "<dotted.ExceptionClass>: <message>".
EXCEPTION_LINE = re.compile(r"^[A-Za-z_][\w.]*:\s*(?P<message>.*)$")


class SpectrumEmailQueue:
	def update_db(self, commit=False, **kwargs):
		if kwargs.get("status") == "Error" and kwargs.get("error"):
			add_error_to_failed_email_alert(self.name, kwargs["error"])
		super().update_db(commit=commit, **kwargs)


def get_error_message(traceback_text: str | None) -> str | None:
	"""Return the message of the last exception in a traceback, without its class name."""
	lines = [line.strip() for line in (traceback_text or "").splitlines() if line.strip()]
	if not lines:
		return None

	last_line = lines[-1]
	match = EXCEPTION_LINE.match(last_line)
	message = match.group("message").strip() if match else ""
	# An exception raised without a message ("smtplib.SMTPServerDisconnected") keeps its class name.
	message = strip_html_tags(message or last_line).strip()
	if len(message) > MAX_ERROR_LENGTH:
		message = message[: MAX_ERROR_LENGTH - 3].rstrip() + "..."
	return message or None


def add_error_to_failed_email_alert(email_queue: str, traceback_text: str | None) -> None:
	"""Append the error message to the newest failed-send alert of this Email Queue.

	Only the newest Alert linked to this queue is touched: Frappe inserts it in the same
	transaction, just before the error is written. It is skipped if it already carries
	the error. This must never break Frappe's own status write, so failures are logged.
	"""
	try:
		message = get_error_message(traceback_text)
		if not message:
			return

		alert = frappe.db.get_value(
			"Notification Log",
			{"document_type": "Email Queue", "document_name": email_queue, "type": "Alert"},
			["name", "subject", "title"],
			order_by="creation desc",
			as_dict=True,
		)
		if not alert:
			return

		suffix = f" {ERROR_LABEL} {message}"
		updates = {}
		for field in ("subject", "title"):
			value = alert.get(field)
			if value and not value.endswith(suffix):
				updates[field] = f"{value.rstrip()}{suffix}"
		if updates:
			frappe.db.set_value("Notification Log", alert.name, updates, update_modified=False)
	except Exception:
		log_error(
			title="Could not add error to failed email alert",
			reference_doctype="Email Queue",
			reference_name=email_queue,
		)
