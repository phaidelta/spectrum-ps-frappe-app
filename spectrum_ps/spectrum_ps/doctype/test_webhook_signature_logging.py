import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from twilio.request_validator import RequestValidator

from spectrum_ps import request_logging
from spectrum_ps.integrations import twilio

TOKEN = "0123456789abcdef0123456789abcdef"
PUBLIC_URL = "https://erp.example.com/api/method/spectrum_ps.api.whatsapp_webhook"
FORM = {"From": "whatsapp:+15550001111", "Body": "hi", "AccountSid": "AC1"}


class TestWebhookSignature(IntegrationTestCase):
	def _check(self, form=None, headers=None, conf=None, signed_url=PUBLIC_URL):
		form = FORM if form is None else form
		conf = {"twilio_auth_token": TOKEN, "twilio_account_sid": "AC1", **(conf or {})}
		headers = {
			"Host": "erp.example.com",
			"X-Twilio-Signature": RequestValidator(TOKEN).compute_signature(signed_url, FORM),
			**(headers or {}),
		}
		request = SimpleNamespace(
			scheme="http", host="frappe:8000", full_path="/api/method/spectrum_ps.api.whatsapp_webhook?"
		)
		with (
			patch.object(twilio.frappe, "conf", frappe._dict(conf)),
			patch.object(twilio, "setting", side_effect=lambda name, default=None: conf.get(name, default)),
			patch.object(twilio.frappe, "get_request_header", side_effect=headers.get),
			patch.object(twilio.frappe.local, "request", request, create=True),
		):
			return twilio.check_webhook_signature({**form, "cmd": "x"}, "http://frappe:8000/x")

	def test_accepts_https_signature_with_forwarded_proto(self):
		result = self._check(headers={"X-Forwarded-Proto": "https"})
		self.assertTrue(result.valid)
		self.assertEqual(result.matched_url, PUBLIC_URL)

	def test_accepts_https_signature_when_proxy_drops_forwarded_proto(self):
		result = self._check(headers={"X-Forwarded-Proto": "http"})
		self.assertTrue(result.valid)
		self.assertEqual(result.details["URLs tried"][0], PUBLIC_URL.replace("https://", "http://"))

	def test_names_the_account_when_signed_by_another_account(self):
		result = self._check(form={**FORM, "AccountSid": "AC2"}, headers={"X-Forwarded-Proto": "https"})
		self.assertFalse(result.valid)
		self.assertIn("AC2", result.reason)
		self.assertIn("AC1", result.reason)

	def test_wrong_token_is_rejected_without_logging_it(self):
		other = "f" * 32
		result = self._check(conf={"twilio_auth_token": other}, headers={"X-Forwarded-Proto": "https"})
		self.assertFalse(result.valid)
		self.assertNotIn(other, json.dumps(result.details) + result.reason)
		self.assertIn(PUBLIC_URL, result.details["URLs tried"])

	def test_missing_signature(self):
		result = self._check(headers={"X-Twilio-Signature": None})
		self.assertFalse(result.valid)
		self.assertIn("X-Twilio-Signature", result.reason)


def _response(status, body):
	return SimpleNamespace(
		status_code=status,
		content_type="application/json",
		is_streamed=False,
		direct_passthrough=False,
		get_data=lambda as_text=False: json.dumps(body),
	)


def _request(path):
	return SimpleNamespace(
		method="POST", path=path, headers={"X-Forwarded-For": "1.2.3.4"}, remote_addr="127.0.0.1"
	)


ERROR_BODY = {
	"exc_type": "PermissionError",
	"_server_messages": json.dumps([json.dumps({"message": "Invalid Twilio signature"})]),
}


class TestFailedApiCallLogging(IntegrationTestCase):
	def _run(self, path, status=403, user="Guest"):
		with (
			patch.object(request_logging, "log_error") as log_error,
			patch.object(request_logging, "get_logger") as get_logger,
			patch.object(request_logging.frappe, "session", frappe._dict(user=user)),
		):
			request_logging.after_request(response=_response(status, ERROR_BODY), request=_request(path))
		return log_error, get_logger.return_value

	def test_guest_call_to_app_method_goes_to_error_log(self):
		log_error, _ = self._run("/api/method/spectrum_ps.api.whatsapp_webhook")
		log_error.assert_called_once()
		kwargs = log_error.call_args.kwargs
		self.assertTrue(kwargs["defer_insert"])
		self.assertIn("PermissionError", kwargs["title"])
		self.assertIn("Invalid Twilio signature", kwargs["message"])
		self.assertIn("1.2.3.4", kwargs["message"])

	def test_signed_in_user_failure_goes_to_file_only(self):
		log_error, file_logger = self._run("/api/method/spectrum_ps.api.whatsapp_webhook", user="a@b.c")
		log_error.assert_not_called()
		file_logger.warning.assert_called_once()

	def test_success_and_server_errors_are_ignored(self):
		for status in (200, 500):
			log_error, file_logger = self._run("/api/method/spectrum_ps.api.whatsapp_webhook", status=status)
			log_error.assert_not_called()
			file_logger.warning.assert_not_called()

	def test_already_logged_request_is_skipped(self):
		with patch.object(request_logging.frappe, "flags", frappe._dict(spectrum_ps_api_error_logged=True)):
			log_error, file_logger = self._run("/api/method/spectrum_ps.api.whatsapp_webhook")
		log_error.assert_not_called()
		file_logger.warning.assert_not_called()
