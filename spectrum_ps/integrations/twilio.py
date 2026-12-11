import json

import frappe
import requests
from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator
from twilio.rest import Client

from spectrum_ps.logger import log_error

from .config import require_setting

TWILIO_ERROR_OUTSIDE_CSW = 63016
"""Twilio error raised when a free-form message can't be sent as we are outside the 24-hour window"""


class FormDictWrapper(dict):
	"""Wrapper around frappe.form_dict to provide the .getall() method expected by Twilio's RequestValidator."""

	def getall(self, key):
		val = self.get(key)
		if val is None:
			return []
		return [val] if not isinstance(val, list) else val


def send_template_message(client: Client, from_whatsapp: str, to_number: str, template: dict):
	content_sid = template.get("content_sid")
	content_variables = template.get("content_variables")

	# Exclude 'body' when using content_sid
	sent_message = client.messages.create(
		from_=from_whatsapp,
		to=to_number,
		content_sid=content_sid,
		content_variables=json.dumps(content_variables) if content_variables is not None else "{}",
	)

	print(f"Template message sent successfully! SID: {sent_message.sid}")
	return sent_message


def send_message_with_fallback(
	client: Client,
	from_whatsapp: str,
	to_number: str,
	freeform_text: str | None = None,
	template: dict | None = None,
	media_url: str | None = None,
	on_template_fallback=None,
	persistent_action: str | None = None,
):
	"""Send free-form, falling back to `template` when the 24-hour window is closed.

	`on_template_fallback`, if given, is called after the template is sent in place of the free-form
	message, e.g. to hold an attachment until the customer replies. `persistent_action` (e.g.
	`geo:<lat>,<lng>|<label>`) makes the free-form message a WhatsApp location pin named by its text.
	"""
	try:
		if freeform_text is not None or media_url:
			# 1. Attempt to send the free-form message (with its attachment, if any)
			print("Attempting to send free-form message...")
			extra = {"media_url": [media_url]} if media_url else {}
			if persistent_action:
				extra["persistent_action"] = [persistent_action]
			message = client.messages.create(
				from_=from_whatsapp, to=to_number, body=freeform_text or "", **extra
			)
			print(f"Free-form message sent successfully! SID: {message.sid}")
			return message
		elif template is not None and template.get("content_sid"):
			print("Attempting to send template message %s..." % template)
			return send_template_message(client, from_whatsapp, to_number, template)
		else:
			print("Nothing is provided to send :/")
	except TwilioRestException as e:
		# Error 63016 means the 24-hour window is closed
		if e.code == TWILIO_ERROR_OUTSIDE_CSW:
			if template is not None and template.get("content_sid"):
				print("24-hour window closed. Falling back to template message...")

				sent_message = send_template_message(client, from_whatsapp, to_number, template)
				if on_template_fallback is not None:
					on_template_fallback()
				return sent_message
			else:
				print("24-hour window closed, but not fallback Template sid provided. Skipping message...")
				if template is not None:
					# The caller wanted the reach-out template, but its ID is empty in Ticket Settings
					log_error(
						title="WhatsApp template not configured: Reach out message",
						message="The 24-hour window is closed and no reach-out template ID is set in "
						"Spectrum PS Ticket Settings, so this message was not delivered.\n"
						f"To: {to_number}",
					)
				return
		else:
			# Raise any other Twilio exceptions (e.g., authentication, invalid numbers)
			print(f"An unexpected Twilio error occurred: {e.msg} (Code: {e.code})")
			raise e


def validate_webhook_signature(url: str, form_data: dict) -> bool:
	"""Validate Twilio X-Twilio-Signature header for incoming webhooks."""

	# Bypass signature verification in local development if configured or needed
	if frappe.conf.get("developer_mode"):
		return True

	signature = frappe.get_request_header("X-Twilio-Signature")
	if not signature:
		return False

	auth_token = require_setting("twilio_auth_token")
	validator = RequestValidator(auth_token)

	# Twilio signs the exact public URL it called, including the query string.
	# Reconstruct it from the proxy headers Frappe sees behind ngrok/reverse proxies.
	forwarded_proto = frappe.get_request_header("X-Forwarded-Proto") or (
		frappe.request.scheme if frappe.request else "https"
	)
	forwarded_host = (
		frappe.get_request_header("X-Forwarded-Host")
		or frappe.get_request_header("Host")
		or (frappe.request.host if frappe.request else None)
	)

	if forwarded_host:
		request_path = (
			frappe.request.full_path.rstrip("?")
			if frappe.request
			else "/api/method/spectrum_ps.api.whatsapp_webhook"
		)
		url = f"{forwarded_proto}://{forwarded_host}{request_path}"

	# Twilio signs only the POST body params, never Frappe's internal query keys.
	params = {k: v for k, v in form_data.items() if k != "cmd"}
	wrapped_params = FormDictWrapper(params)

	return validator.validate(url, wrapped_params, signature)


def send_whatsapp_message(
	to: str | None = None,
	body: str | None = None,
	to_number: str | None = None,
	template: dict | None = None,
	media_url: str | None = None,
	on_template_fallback=None,
	persistent_action: str | None = None,
) -> str | None:
	"""Send an outbound WhatsApp message via Twilio REST API.

	Accepts either 'to' or 'to_number' to maintain backward compatibility across handlers.
	"""
	recipient = to or to_number
	if not recipient:
		raise ValueError("A valid destination phone number ('to' or 'to_number') is required.")

	account_sid = require_setting("twilio_account_sid")
	auth_token = require_setting("twilio_auth_token")
	from_number = require_setting("twilio_whatsapp_number")  # e.g., 'whatsapp:+14155238886'

	# Ensure source number starts with whatsapp:
	if not from_number.startswith("whatsapp:"):
		from_number = f"whatsapp:{from_number}"

	# Ensure destination number starts with whatsapp:
	if not recipient.startswith("whatsapp:"):
		recipient = f"whatsapp:{recipient}"

	client = Client(account_sid, auth_token)

	message = send_message_with_fallback(
		client,
		from_whatsapp=from_number,
		to_number=recipient,
		freeform_text=body,
		template=template,
		media_url=media_url,
		on_template_fallback=on_template_fallback,
		persistent_action=persistent_action,
	)

	if message is not None:
		return message.sid


def send_whatsapp_template_message(
	to: str | None = None,
	content_sid: str = "",
	content_variables: dict | None = None,
	to_number: str | None = None,
) -> str | None:
	"""Send a approved WhatsApp content template via Twilio REST API."""
	recipient = to or to_number

	if not recipient:
		raise ValueError("A valid destination phone number ('to' or 'to_number') is required.")
	if not content_sid:
		raise ValueError("content_sid (Twilio Content Template SID) is required.")

	account_sid = require_setting("twilio_account_sid")
	auth_token = require_setting("twilio_auth_token")
	from_number = require_setting("twilio_whatsapp_number")  # e.g., 'whatsapp:+14155238886'

	# Ensure source number starts with whatsapp:
	if not from_number.startswith("whatsapp:"):
		from_number = f"whatsapp:{from_number}"

	# Ensure destination number starts with whatsapp:
	if not recipient.startswith("whatsapp:"):
		recipient = f"whatsapp:{recipient}"

	client = Client(account_sid, auth_token)

	message = send_template_message(
		client,
		from_number,
		recipient,
		{
			"content_sid": content_sid,
			"content_variables": content_variables,
		},
	)

	return message.sid


def download_twilio_media(media_url: str) -> bytes:
	"""Download an inbound WhatsApp attachment. Twilio media URLs need the account credentials."""
	response = requests.get(
		media_url,
		auth=(require_setting("twilio_account_sid"), require_setting("twilio_auth_token")),
		timeout=30,
	)
	response.raise_for_status()
	return response.content


def fetch_whatsapp_message_body(message_sid: str) -> str | None:
	"""The text of a message sent or received on our WhatsApp number, e.g. the original of a reply."""
	client = Client(require_setting("twilio_account_sid"), require_setting("twilio_auth_token"))
	return client.messages(message_sid).fetch().body
