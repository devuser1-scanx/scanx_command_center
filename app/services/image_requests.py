from __future__ import annotations

import re

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.integrations.notification_service_client import (
    ImageRequestError,
    request_images_card,
)
from app.models.auth import CCUser
from app.schemas.image_requests import ImageRequestResponse
from app.services.audit import record_user_activity

# "Notify sonographer to send images": asks scanx-notification-service to post
# its "Send Images to Patient" card in Google Chat, whatever the report or
# payment status. The service looks the patient up, keeps the image_delivery
# row and handles the card's "Images sent" button; nothing is stored here
# except the audit entry.

# What the notification service accepts as an Acuity appointment ID.
_APPOINTMENT_ID = re.compile(r"^\d{1,64}$")
_REQUESTED_BY_MAX = 100


def _requested_by(actor: CCUser) -> str | None:
    name = f"{actor.first_name or ''} {actor.last_name or ''}".strip()

    return name[:_REQUESTED_BY_MAX] or None


def request_sonographer_images(
    db: Session,
    *,
    appointment_id: str,
    actor: CCUser,
    ip_address: str | None,
    user_agent: str | None,
) -> ImageRequestResponse:
    appointment_id = appointment_id.strip()

    if not _APPOINTMENT_ID.fullmatch(appointment_id):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This appointment ID is not an Acuity appointment ID.",
        )

    try:
        result = request_images_card(appointment_id, _requested_by(actor))
    except ImageRequestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    record_user_activity(
        db,
        actor_user_id=actor.id,
        action="patient.image_request_sent",
        resource_type="appointment",
        resource_id=appointment_id,
        details={
            "source": "command_center",
            "status": result.status,
            "delivery_id": result.delivery_id,
        },
        ip_address=ip_address,
        user_agent=user_agent,
    )
    db.commit()

    return ImageRequestResponse(
        status=result.status,
        appointment_id=appointment_id,
        delivery_id=result.delivery_id,
        patient=result.patient,
        card_posted_at=result.card_posted_at,
    )
