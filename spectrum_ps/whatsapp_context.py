"""WhatsApp locations and replies, in both directions between WhatsApp and the ticket's Raven channel.

Twilio sends a shared location as `MessageType=location` with `Latitude`, `Longitude` and, for a
place pin, `Label` and `Address`. A reply to an earlier message carries `OriginalRepliedMessageSid`.
Twilio cannot send a reply that WhatsApp shows as quoted (there is no outbound reply context), so a
reply going out to WhatsApp quotes the original message in its text instead. Reactions never reach
the webhook, and WhatsApp does not offer live location to business accounts.
"""

import html
import re
from urllib.parse import quote

import frappe
from frappe import _

from spectrum_ps.logger import log_error

from .chat.sender_roles import staff_role, ticket_for_channel, with_role
from .messaging import PARTY_DOCTYPES, get_party_role_label, party_field

INBOUND_QUEUE = "Customer Message Inbound Queue"
OUTBOUND_QUEUE = "Customer Message Outbound Queue"

QUOTE_SNIPPET_LENGTH = 80
"""How much of the original message a WhatsApp reply quotes"""

_TAG_RE = re.compile(r"<[^>]*>")
_BLOCK_END_RE = re.compile(r"</(p|div|blockquote|li)>|<br\s*/?>", re.IGNORECASE)


def html_to_text(value: str | None) -> str:
	"""Raven stores message text as HTML; strip it down to plain text, keeping line breaks."""
	value = _BLOCK_END_RE.sub("\n", value or "")
	text = html.unescape(_TAG_RE.sub("", value))
	return "\n".join(line.strip() for line in text.splitlines() if line.strip())


# Locations


def get_inbound_location(form) -> frappe._dict | None:
	"""The location a WhatsApp message shared, or None. Coordinates are kept as Twilio sent them."""
	latitude = (form.get("Latitude") or "").strip()
	longitude = (form.get("Longitude") or "").strip()
	if not latitude or not longitude:
		return None

	try:
		if not (-90 <= float(latitude) <= 90 and -180 <= float(longitude) <= 180):
			return None
	except ValueError:
		return None

	return frappe._dict(
		latitude=latitude,
		longitude=longitude,
		label=(form.get("Label") or "").strip(),
		address=(form.get("Address") or "").strip(),
	)


def location_maps_url(location) -> str:
	return "https://www.google.com/maps/search/?api=1&query=" + quote(
		f"{location['latitude']},{location['longitude']}", safe=","
	)


def location_title(location) -> str:
	"""`Label, Address` for a place pin, or "Location" for a plain current-location share."""
	return ", ".join(part for part in (location.get("label"), location.get("address")) if part) or _(
		"Location"
	)


def location_plain_text(location) -> str:
	"""One line for WhatsApp text and the inbound queue: `📍 <title>: <maps link>`."""
	return f"📍 {location_title(location)}: {location_maps_url(location)}"


def location_raven_html(location) -> str:
	"""The Raven message for a shared location: its name and a Google Maps link, which the chat apps show as a map."""
	url = html.escape(location_maps_url(location))
	return f'<p>📍 {html.escape(location_title(location))}</p><p><a href="{url}">{url}</a></p>'


def location_persistent_action(location) -> str:
	"""Twilio's `PersistentAction` for an outbound WhatsApp location pin: `geo:<lat>,<lng>|<label>`."""
	action = f"geo:{location['latitude']},{location['longitude']}"
	if detail := location.get("address") or location.get("label"):
		action += f"|{detail.replace('|', ' ')}"
	return action


# Replies


def find_raven_message_for_sid(message_sid: str | None, channel_id: str) -> str | None:
	"""The Raven message in `channel_id` that a WhatsApp message (by Twilio SID) became or was sent from.

	Inbound messages are found through the inbound queue, messages sent to WhatsApp through the
	outbound queue. Raven only lets a reply link a message in the same channel.
	"""
	if not message_sid:
		return None

	for doctype in (INBOUND_QUEUE, OUTBOUND_QUEUE):
		for raven_message in frappe.get_all(
			doctype,
			filters={"message_sid": message_sid, "raven_message": ["is", "set"]},
			pluck="raven_message",
			order_by="creation asc",
			limit=5,
		):
			if frappe.db.get_value("Raven Message", raven_message, "channel_id") == channel_id:
				return raven_message

	return None


def get_original_message_body(message_sid: str | None) -> str | None:
	"""Text of a WhatsApp message that has no Raven message, e.g. a template notification, from Twilio."""
	if not message_sid:
		return None

	from .integrations.twilio import fetch_whatsapp_message_body

	try:
		return (fetch_whatsapp_message_body(message_sid) or "").strip() or None
	except Exception:
		log_error(
			title="WhatsApp reply: original message could not be fetched",
			message=f"Message: {message_sid}\n{frappe.get_traceback()}",
		)
		return None


def get_inbound_reply(form, channel_id: str) -> frappe._dict:
	"""What an inbound WhatsApp message replies to.

	Returns `raven_message` (the Raven message to link the reply to) when the original is in the
	channel, else `quoted_text` (the original's text from Twilio) when it can be fetched. Both are
	None for a message that is not a reply.
	"""
	original_sid = (form.get("OriginalRepliedMessageSid") or "").strip()
	if not original_sid:
		return frappe._dict(raven_message=None, quoted_text=None)

	if raven_message := find_raven_message_for_sid(original_sid, channel_id):
		return frappe._dict(raven_message=raven_message, quoted_text=None)

	return frappe._dict(raven_message=None, quoted_text=get_original_message_body(original_sid))


def quoted_raven_html(quoted_text: str) -> str:
	"""A Raven blockquote of a message that is not in the channel (e.g. a template notification)."""
	return "<blockquote><p>{}</p></blockquote>".format(
		html.escape(_snippet(quoted_text, QUOTE_SNIPPET_LENGTH * 2))
	)


def _snippet(text: str, length: int = QUOTE_SNIPPET_LENGTH) -> str:
	text = " ".join((text or "").split())
	return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def get_bot_party(raven_user: str):
	"""The Customer or Realtor who talks through this bot's Raven User, or None."""
	for party_doctype in PARTY_DOCTYPES:
		name = frappe.db.get_value(
			party_doctype, {party_field(party_doctype, "raven_bot"): raven_user}, "name"
		)
		if name:
			return frappe.get_doc(party_doctype, name)
	return None


def _raven_message_author(message) -> str:
	if message.bot:
		if party := get_bot_party(message.bot):
			display_name = party.get(party_field(party.doctype, "display_name")) or party.name
			return f"{display_name.strip()} ({get_party_role_label(party.doctype)})"
		return frappe.db.get_value("Raven User", message.bot, "full_name") or message.bot

	user = frappe.db.get_value("User", message.owner, ["first_name", "full_name"], as_dict=True) or {}
	name = (user.get("first_name") or user.get("full_name") or message.owner or "").strip()
	# Staff are named with their role in this ticket's chat, as in the chat apps
	ticket = ticket_for_channel(message.get("channel_id"))
	return with_role(name, staff_role(message.owner, ticket)) if message.owner else name


def whatsapp_quote_for_raven_message(raven_message: str | None) -> str | None:
	"""A WhatsApp quote line for a Raven message: `> Name: text…`, or None when there is nothing to quote."""
	if not raven_message:
		return None

	message = frappe.db.get_value(
		"Raven Message",
		raven_message,
		["text", "message_type", "file", "owner", "bot", "channel_id"],
		as_dict=True,
	)
	if not message:
		return None

	text = _snippet(html_to_text(message.text))
	if not text:
		if message.message_type == "Image":
			text = _("📷 Photo")
		elif message.message_type == "File":
			text = _("📎 File")
		else:
			return None

	author = _raven_message_author(message)
	return f"> {author}: {text}" if author else f"> {text}"


def whatsapp_quote_for_text(quoted_text: str | None) -> str | None:
	"""A WhatsApp quote line for text that has no Raven message."""
	return f"> {_snippet(quoted_text)}" if quoted_text else None
