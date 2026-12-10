from __future__ import annotations

from pydantic import BaseModel


class ImageRequestResponse(BaseModel):
    """The result of "Notify sonographer to send images".

    status: posted (a new card is in the Chat space) | already_open (an earlier
    card for this appointment has not been marked "Images sent" yet).
    """

    status: str
    appointment_id: str
    delivery_id: int | None
    patient: str | None
    card_posted_at: str | None
