from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.core.config import settings

# Client for scanx-notification-service's "Send Images to Patient" request.
# The service owns the Google Chat card and its "Images sent" button: Command
# Center only sends the appointment ID and who asked. Never log the ID token:
# it is a credential.
logger = logging.getLogger(__name__)

# Cloud Run's metadata server mints an ID token for the runtime service
# account. format=full is required: without it the token has no `email` claim
# and the notification service answers 403.
METADATA_IDENTITY_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
)

# The service calls Acuity (<=15 s) and Google Chat (<=20 s) before answering.
REQUEST_TIMEOUT_SECONDS = 45.0
METADATA_TIMEOUT_SECONDS = 5.0

# Upstream answers whose `detail` is written for staff, passed through as is.
_STAFF_FACING_STATUSES = frozenset({404, 409, 502, 503})


class ImageRequestError(Exception):
    """The message is safe to show to staff; status_code is the HTTP status to
    answer the frontend with."""

    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ImageRequestResult:
    status: str  # "posted" | "already_open"
    delivery_id: int | None
    patient: str | None
    card_posted_at: str | None


def _fetch_id_token(audience: str) -> str:
    response = httpx.get(
        METADATA_IDENTITY_URL,
        params={"audience": audience, "format": "full"},
        headers={"Metadata-Flavor": "Google"},
        timeout=METADATA_TIMEOUT_SECONDS,
    )
    response.raise_for_status()

    return response.text.strip()


def _detail(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None

    detail = body.get("detail") if isinstance(body, dict) else None

    return detail if isinstance(detail, str) and detail.strip() else None


def request_images_card(appointment_id: str, requested_by: str | None) -> ImageRequestResult:
    """Asks the notification service to post the card for an appointment.

    Safe to retry: the service never posts two open cards for one appointment.
    """
    base = (settings.notification_service_url or "").strip().rstrip("/")

    if not base:
        raise ImageRequestError(
            "Notifying the sonographer is not configured.",
            status_code=503,
        )

    try:
        token = _fetch_id_token(base)
    except httpx.HTTPError as exc:
        # Only the exception's class name is logged, never the credential.
        logger.warning(
            "Cloud Run metadata server unavailable for the notification service call: %s",
            type(exc).__name__,
        )

        raise ImageRequestError(
            "Couldn't reach the notification service. Please try again.",
            status_code=503,
        ) from exc

    try:
        response = httpx.post(
            f"{base}/requests/images",
            json={"appointment_id": appointment_id, "requested_by": requested_by},
            headers={"Authorization": f"Bearer {token}"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        logger.warning("Notification service request failed: %s", type(exc).__name__)

        raise ImageRequestError(
            "Couldn't reach the notification service. Please try again.",
            status_code=503,
        ) from exc

    if response.status_code in (200, 201):
        data = response.json()

        return ImageRequestResult(
            status=str(data["status"]),
            delivery_id=data.get("delivery_id"),
            patient=data.get("patient"),
            card_posted_at=data.get("card_posted_at"),
        )

    if response.status_code in _STAFF_FACING_STATUSES:
        raise ImageRequestError(
            _detail(response) or "The request failed. Please try again.",
            status_code=response.status_code,
        )

    # 401/403 (token or allowlist), 422 (our payload) or anything else: a
    # configuration or programming problem. Log it; don't show internals.
    logger.error(
        "Notification service answered HTTP %s to an image request (appointment_id=%s): %s",
        response.status_code,
        appointment_id,
        _detail(response),
    )

    raise ImageRequestError(
        "Couldn't notify the sonographer because of a configuration problem. "
        "Please tell an administrator.",
        status_code=502,
    )
