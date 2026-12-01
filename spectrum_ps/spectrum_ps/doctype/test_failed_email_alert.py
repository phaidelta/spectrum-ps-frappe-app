from unittest.mock import patch

import frappe
from frappe.email.doctype.email_queue.email_queue import SendMailContext
from frappe.tests import IntegrationTestCase

from spectrum_ps.overrides import email_queue
from spectrum_ps.overrides.email_queue import (
	SpectrumEmailQueue,
	add_error_to_failed_email_alert,
	get_error_message,
)

PRINT_ERROR = "Not allowed to print cancelled documents"
TRACEBACK = (
	"Traceback (most recent call last):\n"
	'  File "apps/frappe/frappe/www/printview.py", line 596, in validate_print_for_docstatus\n'
	'    frappe.throw(_("Not allowed to print cancelled documents"), frappe.PermissionError)\n'
	f"frappe.exceptions.PermissionError: {PRINT_ERROR}\n"
)


def make_alert(queue_name, subject="Failed to send email with subject: Invoice ACC-SINV-1"):
	return frappe.get_doc(
		{
			"doctype": "Notification Log",
			"type": "Alert",
			"for_user": "Administrator",
			"from_user": "Administrator",
			"document_type": "Email Queue",
			"document_name": queue_name,
			"subject": subject,
		}
	).insert(ignore_permissions=True)


def make_queue(subject="Invoice ACC-SINV-1 is available"):
	return frappe.get_doc(
		{
			"doctype": "Email Queue",
			"status": "Sending",
			"sender": "test@example.com",
			"message": f"Subject: {subject}\n\nBody",
		}
	).insert(ignore_permissions=True)


class TestGetErrorMessage(IntegrationTestCase):
	def test_message_of_last_exception_without_class_name(self):
		self.assertEqual(get_error_message(TRACEBACK), PRINT_ERROR)

	def test_exception_without_message_keeps_class_name(self):
		tb = "Traceback (most recent call last):\n  ...\nsmtplib.SMTPServerDisconnected\n"
		self.assertEqual(get_error_message(tb), "smtplib.SMTPServerDisconnected")

	def test_html_is_stripped_and_long_messages_are_cut(self):
		self.assertEqual(get_error_message("frappe.ValidationError: <b>Bad</b> value"), "Bad value")
		message = get_error_message("Exception: " + "x" * 1000)
		self.assertEqual(len(message), email_queue.MAX_ERROR_LENGTH)
		self.assertTrue(message.endswith("..."))

	def test_empty_traceback(self):
		self.assertIsNone(get_error_message(None))
		self.assertIsNone(get_error_message("\n \n"))


class TestAddErrorToFailedEmailAlert(IntegrationTestCase):
	def test_newest_alert_of_the_queue_gets_the_error_once(self):
		older = make_alert("queue-a", "Failed to send email with subject: older")
		newer = make_alert("queue-a")
		frappe.db.set_value("Notification Log", older.name, "creation", "2000-01-01 00:00:00")
		other_queue = make_alert("queue-b")

		add_error_to_failed_email_alert("queue-a", TRACEBACK)
		add_error_to_failed_email_alert("queue-a", TRACEBACK)

		expected = f"Failed to send email with subject: Invoice ACC-SINV-1 Error: {PRINT_ERROR}"
		newer.reload()
		self.assertEqual(newer.subject, expected)
		self.assertEqual(newer.title, expected)
		self.assertEqual(frappe.db.get_value("Notification Log", older.name, "subject"), older.subject)
		self.assertEqual(
			frappe.db.get_value("Notification Log", other_queue.name, "subject"), other_queue.subject
		)

	def test_no_alert_or_no_error_does_nothing(self):
		alert = make_alert("queue-c")

		add_error_to_failed_email_alert("queue-missing", TRACEBACK)
		add_error_to_failed_email_alert("queue-c", "")

		self.assertEqual(frappe.db.get_value("Notification Log", alert.name, "subject"), alert.subject)

	def test_failure_is_logged_not_raised(self):
		with (
			patch.object(email_queue.frappe.db, "get_value", side_effect=Exception("boom")),
			patch.object(email_queue.frappe, "log_error") as log_error,
		):
			add_error_to_failed_email_alert("queue-d", TRACEBACK)

		log_error.assert_called_once()


class TestEmailQueueOverride(IntegrationTestCase):
	def test_email_queue_controller_is_extended(self):
		self.assertTrue(issubclass(frappe.get_controller("Email Queue"), SpectrumEmailQueue))

	def test_failed_send_alert_includes_error(self):
		"""Mirror Frappe's order: the alert is inserted, then status Error and the error are written."""
		queue = make_queue()

		SendMailContext(queue).notify_failed_email()
		queue.update_status(status="Error", error=TRACEBACK)

		subject = frappe.db.get_value(
			"Notification Log",
			{"document_type": "Email Queue", "document_name": queue.name},
			"subject",
		)
		self.assertEqual(
			subject,
			f"Failed to send email with subject: Invoice ACC-SINV-1 is available Error: {PRINT_ERROR}",
		)
		self.assertEqual(frappe.db.get_value("Email Queue", queue.name, "status"), "Error")

	def test_retryable_failure_does_not_touch_alerts(self):
		queue = make_queue()
		alert = make_alert(queue.name)

		queue.update_status(status="Not Sent", error=TRACEBACK, retry=1)

		self.assertEqual(frappe.db.get_value("Notification Log", alert.name, "subject"), alert.subject)
