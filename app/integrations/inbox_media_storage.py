from __future__ import annotations

from functools import lru_cache

from google.cloud import storage

from app.core.config import settings

# Copies of the files patients send (Patient Inbox attachments), in the private
# INBOX_MEDIA_BUCKET, at "<conversation id>/<message id>/<index>". Only the
# service account reads them; staff get them through the API, never by link.

_TIMEOUT = 60.0


@lru_cache
def _client() -> storage.Client:
    return storage.Client()


def _bucket() -> storage.Bucket:
    return _client().bucket(settings.inbox_media_bucket)


def read(path: str) -> tuple[bytes, str | None] | None:
    """The stored copy and its content type, or None if there is none."""
    blob = _bucket().get_blob(path, timeout=_TIMEOUT)

    if blob is None:
        return None

    return blob.download_as_bytes(timeout=_TIMEOUT), blob.content_type


def write(path: str, content: bytes, content_type: str) -> None:
    _bucket().blob(path).upload_from_string(content, content_type=content_type, timeout=_TIMEOUT)
