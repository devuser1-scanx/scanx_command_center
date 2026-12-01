from __future__ import annotations

import logging
import re
import uuid
from html import escape

import httpx

from app.core.config import settings
from app.integrations import inbox_store
from app.repositories import inbox as inbox_repository
from app.services import inbox

# Messages patients send us (texts, RCS replies and attachments), as Twilio
# posts them to INCOMING_PATH. Each one is saved to its Firestore conversation
# (the Patient Inbox), then the team is alerted in Google Chat and a
# RESCHEDULE / CONFIRM reply is passed on to n8n, as the standalone Inbox
# service did. Never log the message text or a full phone number.

logger = logging.getLogger(__name__)

INCOMING_PATH = "/inbox/webhooks/twilio/incoming"

# Replies n8n acts on (appointment reschedule / confirmation flows).
N8N_KEYWORDS = frozenset({"RESCHEDULE", "CONFIRM"})
N8N_INBOUND_PATH = "/sms-inbound"

# Twilio allows at most 10 attachments on a message.
MAX_MEDIA = 10
ATTACHMENT_PREVIEW = "📎 Attachment"

_CHANNEL_PREFIX = re.compile(r"^[A-Za-z]+:")
_TIMEOUT = 10.0


def patient_number(raw: str) -> str:
    """The patient's number without Twilio's channel prefix ("rcs:+1469...",
    "whatsapp:+1469..." -> "+1469...")."""
    return _CHANNEL_PREFIX.sub("", raw.strip())


def media_items(params: dict[str, str]) -> list[dict[str, str]]:
    """Every attachment Twilio reported: its (Twilio-hosted) URL and type."""
    try:
        count = int(params.get("NumMedia") or 0)
    except ValueError:
        count = 0

    items: list[dict[str, str]] = []

    for index in range(min(max(count, 0), MAX_MEDIA)):
        url = params.get(f"MediaUrl{index}")

        if url:
            items.append({"url": url, "contentType": params.get(f"MediaContentType{index}") or ""})

    return items


def handle_incoming(params: dict[str, str]) -> None:
    """Saves one incoming message and runs its side effects. Raises only when
    the message could not be saved, so Twilio can try its fallback URL; the
    Google Chat alert and the n8n forward are best-effort."""
    phone = patient_number(params.get("From") or "")
    conversation_id = re.sub(r"\D", "", phone)

    if not conversation_id:
        logger.warning("Incoming message without a usable sender; ignored.")
        return

    body = params.get("Body") or ""
    media = media_items(params)
    preview = body or (ATTACHMENT_PREVIEW if media else "")
    message_sid = params.get("MessageSid") or params.get("SmsSid") or f"no-sid-{uuid.uuid4()}"
    to_number = params.get("To")

    is_new = inbox_store.record_inbound(
        conversation_id,
        message_id=message_sid,
        patient_phone=phone,
        business_phone=to_number,
        last_message=preview,
        message={
            "sid": message_sid,
            "direction": "inbound",
            "body": body,
            "from": phone,
            "to": to_number,
            # mediaUrl: the first attachment, as the standalone Inbox stored it.
            "mediaUrl": media[0]["url"] if media else None,
            "media": media,
            "status": "received",
        },
    )

    if not is_new:
        # Twilio retried a message already saved: its alert was already sent.
        logger.info("Incoming message %s already recorded; skipped.", message_sid)
        return

    patient_name = inbox._patient_names([phone]).get(inbox_repository.last_ten_digits(phone))

    _notify_google_chat(conversation_id, phone, patient_name, preview)

    if body.strip().upper() in N8N_KEYWORDS:
        _forward_to_n8n(params)


# ---------------------------------------------------------------------
# Side effects (best-effort)
# ---------------------------------------------------------------------


def _inbox_link(conversation_id: str) -> str:
    return f"{settings.frontend_base_url.rstrip('/')}/messages?conversation={conversation_id}"


def build_chat_card(
    conversation_id: str, phone: str, patient_name: str | None, preview: str
) -> dict:
    """The "New Patient Message In Inbox" card, as the standalone Inbox sent it."""

    def paragraph(text: str) -> dict:
        return {"textParagraph": {"text": text}}

    return {
        "cardsV2": [
            {
                "cardId": "sms_inbox_card",
                "card": {
                    "header": {
                        "title": "🔔 New Patient Message In Inbox",
                        "subtitle": "Please reply via Message Inbox. Find patient details below.",
                    },
                    "sections": [
                        {
                            "widgets": [
                                paragraph(
                                    "<b>Patient Name:</b> "
                                    + escape(patient_name or "Not an existing patient")
                                ),
                                paragraph(f"<b>Patient Phone:</b> {escape(phone)}"),
                                paragraph(f"<b>Message:</b> {escape(preview)}"),
                                {
                                    "buttonList": {
                                        "buttons": [
                                            {
                                                "text": "Open Inbox",
                                                "onClick": {
                                                    "openLink": {
                                                        "url": _inbox_link(conversation_id)
                                                    }
                                                },
                                            }
                                        ]
                                    }
                                },
                            ]
                        }
                    ],
                },
            }
        ]
    }


def _notify_google_chat(
    conversation_id: str, phone: str, patient_name: str | None, preview: str
) -> None:
    webhook = settings.gchat_webhook_inbox

    if not webhook:
        logger.warning("GCHAT_WEBHOOK_INBOX is not set; no Google Chat alert sent.")
        return

    try:
        response = httpx.post(
            webhook,
            json=build_chat_card(conversation_id, phone, patient_name, preview),
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("Google Chat alert for an incoming message failed.")


def _forward_to_n8n(params: dict[str, str]) -> None:
    """Passes Twilio's original form on to n8n, which expects exactly that."""
    url = f"{settings.n8n_webhook_base_url.rstrip('/')}{N8N_INBOUND_PATH}"

    try:
        response = httpx.post(url, data=params, timeout=_TIMEOUT)
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("Forwarding an incoming reply to n8n failed.")
