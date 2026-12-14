import json
import re
from dataclasses import dataclass, field

import frappe
import requests
from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator
from twilio.rest import Client

from spectrum_ps.logger import log_error

from .config import require_setting, setting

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


WEBHOOK_PATH = "/api/method/spectrum_ps.api.whatsapp_webhook"
AUTH_TOKEN_PATTERN = re.compile(r"^[0-9a-fA-F]{32}$")


@dataclass
class WebhookSignatureCheck:
	"""Result of checking a Twilio webhook's X-Twilio-Signature.

	`details` explains a rejection (URLs tried, proxy headers, account SIDs). It never holds the auth
	token, the signature or the message's values, so it can go to the Error Log as is.
	"""

	valid: bool
	reason: str = ""
	matched_url: str | None = None
	details: dict = field(default_factory=dict)


def _webhook_candidate_urls(fallback_url: str) -> tuple[list[str], dict]:
	"""The public URLs Twilio may have signed, most likely first, and the headers they came from.

	Twilio signs the exact URL it called, including the query string. Behind the proxies (TLS
	terminator → outer nginx → Frappe's nginx → werkzeug) werkzeug only sees http://, so the URL
	is rebuilt from X-Forwarded-Proto / X-Forwarded-Host / Host. If a proxy in front does not set
	X-Forwarded-Proto, the scheme comes out as http although Twilio called https, so the other scheme
	is tried too. The signature still needs the auth token, so this accepts nothing unsigned.
	"""
	request = frappe.request if getattr(frappe.local, "request", None) else None
	headers = {
		name: frappe.get_request_header(name)
		for name in ("Host", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Forwarded-For")
	}
	proto = (headers["X-Forwarded-Proto"] or (request.scheme if request else "") or "https").split(",")[0]
	host = (headers["X-Forwarded-Host"] or headers["Host"] or (request.host if request else "")).split(",")[0]
	proto, host = proto.strip(), host.strip()

	urls = []
	if host:
		path = request.full_path.rstrip("?") if request else WEBHOOK_PATH
		urls.append(f"{proto}://{host}{path}")
	elif fallback_url:
		urls.append(fallback_url)

	for url in list(urls):
		for scheme, other in (("http://", "https://"), ("https://", "http://")):
			if url.startswith(scheme):
				urls.append(other + url[len(scheme) :])
				break

	return urls, headers


def check_webhook_signature(form_data: dict, request_url: str = "") -> WebhookSignatureCheck:
	"""Check the X-Twilio-Signature header of an incoming webhook and say why it fails."""

	# Bypass signature verification in local development
	if frappe.conf.get("developer_mode"):
		return WebhookSignatureCheck(valid=True, reason="developer_mode")

	# Twilio signs only the POST body params, never Frappe's internal query keys.
	params = {k: v for k, v in form_data.items() if k != "cmd"}
	urls, headers = _webhook_candidate_urls(request_url)
	configured_sid = setting("twilio_account_sid") or ""
	request_sid = params.get("AccountSid") or ""
	auth_token = str(setting("twilio_auth_token") or "")

	details = {
		"Request URL seen by Frappe": request_url,
		"URLs tried": urls,
		"Proxy headers": headers,
		"AccountSid in request": request_sid or "(none)",
		"twilio_account_sid in site config": configured_sid or "(not set)",
		"twilio_auth_token in site config": "set" if auth_token else "not set",
		"Parameters received": sorted(params),
	}

	signature = frappe.get_request_header("X-Twilio-Signature")
	if not signature:
		return WebhookSignatureCheck(False, "No X-Twilio-Signature header", details=details)
	if not auth_token:
		return WebhookSignatureCheck(False, "twilio_auth_token is not set in site config", details=details)

	validator = RequestValidator(auth_token)
	wrapped_params = FormDictWrapper(params)
	for url in urls:
		# validate() also tries the URL with and without an explicit :443/:80 port
		if validator.validate(url, wrapped_params, signature):
			return WebhookSignatureCheck(True, matched_url=url, details=details)

	if request_sid and configured_sid and request_sid != configured_sid:
		reason = (
			f"Signed by Twilio account {request_sid}, but site config has {configured_sid}. Twilio signs "
			"with the Auth Token of the account that owns the number, so set twilio_account_sid and "
			"twilio_auth_token to that account's (a sub-account has its own Auth Token)."
		)
	elif not AUTH_TOKEN_PATTERN.match(auth_token):
		reason = (
			"Signature does not match, and twilio_auth_token does not look like an Auth Token (32 "
			"hex characters). An API key secret cannot check webhook signatures; use the "
			"account's Auth Token."
		)
	else:
		reason = (
			"Signature does not match any of the URLs tried. Either twilio_auth_token is not the current "
			"Auth Token of the account that owns the number (check it was not rotated, and that it is the "
			"sub-account's, not the parent's), or the webhook URL set in Twilio differs from the URLs "
			"tried (host, path or query string)."
		)
	return WebhookSignatureCheck(False, reason, details=details)


def validate_webhook_signature(url: str, form_data: dict) -> bool:
	"""Validate Twilio X-Twilio-Signature header for incoming webhooks."""
	return check_webhook_signature(form_data, url).valid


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
