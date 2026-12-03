from __future__ import annotations

import logging
import mimetypes
import re
from dataclasses import dataclass

from fastapi import HTTPException, status

from app.core.config import settings
from app.integrations import inbox_media_storage, inbox_store, twilio_media
from app.services import inbox

# Files patients send (Patient Inbox attachments). The webhook keeps Twilio's
# media URL on the message; the first time someone opens the file it is
# downloaded from Twilio and a copy kept in INBOX_MEDIA_BUCKET (its path saved on
# the message), which later views read instead. Messages saved by the standalone
# Inbox (only `mediaUrl`) work the same way.

logger = logging.getLogger(__name__)

MAX_BYTES = 10 * 1024 * 1024

# Message ids: Twilio message sids, or Firestore's generated ids.
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Shown in the page (opened in a new tab, played, previewed). Anything else -
# HTML, SVG, unknown types - is only ever downloaded, never opened, since a file
# opened from the page would run with the page's access.
INLINE_TYPES = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/heic",
        "image/heif",
        "image/bmp",
        "application/pdf",
        "audio/mpeg",
        "audio/mp4",
        "audio/aac",
        "audio/ogg",
        "audio/wav",
        "audio/amr",
        "audio/3gpp",
        "video/mp4",
        "video/quicktime",
        "video/3gpp",
        "video/webm",
        "text/plain",
    }
)

_NOT_FOUND = "Attachment not found."


@dataclass(frozen=True)
class Attachment:
    content: bytes
    # What it is served as: its own type when safe to open, otherwise
    # application/octet-stream.
    media_type: str
    filename: str
    inline: bool


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)


def _attachment(content: bytes, content_type: str | None, index: int) -> Attachment:
    base = (content_type or "").split(";")[0].strip().lower()
    inline = base in INLINE_TYPES
    extension = (mimetypes.guess_extension(base) or "") if base else ""

    return Attachment(
        content=content,
        media_type=base if inline else "application/octet-stream",
        filename=f"attachment-{index + 1}{extension}",
        inline=inline,
    )


def get_attachment(conversation_id: str, message_id: str, index: int) -> Attachment:
    inbox._check_id(conversation_id)

    if not _MESSAGE_ID.match(message_id):
        raise _not_found()

    message = inbox_store.get_message(conversation_id, message_id)

    if message is None:
        raise _not_found()

    items = inbox.media_items(message)

    if not 0 <= index < len(items):
        raise _not_found()

    item = items[index]
    path = item.get("path")

    if path and settings.inbox_media_bucket:
        try:
            stored = inbox_media_storage.read(str(path))
        except Exception:
            logger.exception("Reading a stored inbox attachment failed; trying Twilio.")
            stored = None

        if stored is not None:
            content, content_type = stored

            return _attachment(content, content_type or item.get("contentType"), index)

    url = item.get("url")

    if not url:
        raise _not_found()

    try:
        content, content_type = twilio_media.download(str(url), MAX_BYTES)
    except twilio_media.MediaTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="This attachment is larger than 10 MB and can't be shown here.",
        ) from exc
    except twilio_media.MediaUnavailableError as exc:
        logger.warning("Inbox attachment unavailable from Twilio: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The attachment could not be fetched from Twilio.",
        ) from exc

    content_type = content_type or item.get("contentType") or "application/octet-stream"

    if settings.inbox_media_bucket:
        _keep_copy(conversation_id, message_id, index, items, content, content_type)

    return _attachment(content, content_type, index)


def _keep_copy(
    conversation_id: str,
    message_id: str,
    index: int,
    items: list[dict],
    content: bytes,
    content_type: str,
) -> None:
    """Best-effort: a failed copy only means the next view asks Twilio again."""
    path = f"{conversation_id}/{message_id}/{index}"

    try:
        inbox_media_storage.write(path, content, content_type)
        updated = list(items)
        updated[index] = {
            **items[index],
            "path": path,
            "contentType": content_type,
            "size": len(content),
        }
        inbox_store.set_media(conversation_id, message_id, updated)
    except Exception:
        logger.exception("Keeping a copy of an inbox attachment failed.")
