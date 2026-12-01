from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.core.config import settings
from app.integrations.twilio_client import validate_twilio_signature
from app.services import inbox_incoming

# Called by Twilio when a patient messages us, not by a signed-in user:
# authenticated by Twilio's X-Twilio-Signature instead. Set as the Messaging
# Service's incoming-message URL: <PUBLIC_API_BASE_URL>/inbox/webhooks/twilio/incoming
# (HTTP POST). Never log the form body (it holds phone numbers and messages).
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/inbox/webhooks/twilio")

# An empty TwiML answer: Twilio sends no automatic reply.
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


def _signed_url(request: Request) -> str:
    """The URL Twilio signed: the configured public base URL when there is one
    (behind Cloud Run the request's own scheme and host can differ), otherwise
    the request's URL."""
    if settings.public_api_base_url:
        return f"{settings.public_api_base_url.rstrip('/')}{inbox_incoming.INCOMING_PATH}"

    return str(request.url)


@router.post("/incoming")
async def incoming_message(request: Request) -> Response:
    form = await request.form()
    params = {key: str(value) for key, value in form.items()}

    if not validate_twilio_signature(
        url=_signed_url(request),
        params=params,
        signature=request.headers.get("x-twilio-signature"),
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Invalid Twilio signature."
        )

    try:
        # Firestore and the alerts are blocking calls: kept off the event loop.
        await asyncio.to_thread(inbox_incoming.handle_incoming, params)
    except Exception:
        # Not saved: an error lets Twilio try the fallback URL, if one is set.
        logger.exception("An incoming message could not be saved to the inbox.")
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)

    return Response(content=EMPTY_TWIML, media_type="text/xml")
