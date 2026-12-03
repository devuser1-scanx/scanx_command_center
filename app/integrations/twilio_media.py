from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from app.core.config import settings

# Downloads a file a patient sent, from the media URL Twilio gave the webhook
# (https://api.twilio.com/.../Media/ME...). Twilio asks for the account's
# credentials, then redirects to its file storage; httpx drops the credentials
# on that redirect (another origin), so they never leave Twilio.

_TIMEOUT = 30.0


class MediaUnavailableError(Exception):
    """Not a Twilio media URL, Twilio is not configured, or the download failed."""


class MediaTooLargeError(Exception):
    pass


def _is_twilio_url(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()

    return parts.scheme == "https" and (host == "twilio.com" or host.endswith(".twilio.com"))


def download(
    url: str, max_bytes: int, *, transport: httpx.BaseTransport | None = None
) -> tuple[bytes, str | None]:
    """The file and its content type. Never reads more than `max_bytes`."""
    # The URL comes from our own Firestore, but only Twilio is ever asked, so a
    # bad stored value cannot make the API fetch anything else.
    if not _is_twilio_url(url):
        raise MediaUnavailableError("Not a Twilio media URL.")

    if not settings.twilio_account_sid or not settings.twilio_auth_token:
        raise MediaUnavailableError("Twilio is not configured.")

    try:
        auth = (settings.twilio_account_sid, settings.twilio_auth_token)

        with (
            httpx.Client(follow_redirects=True, timeout=_TIMEOUT, transport=transport) as client,
            client.stream("GET", url, auth=auth) as response,
        ):
            if response.status_code >= 400:
                raise MediaUnavailableError(f"Twilio answered {response.status_code}.")

            declared = response.headers.get("content-length")

            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise MediaTooLargeError()

            content = bytearray()

            for chunk in response.iter_bytes():
                content.extend(chunk)

                if len(content) > max_bytes:
                    raise MediaTooLargeError()

            content_type = (response.headers.get("content-type") or "").split(";")[0].strip()

            return bytes(content), content_type or None
    except httpx.HTTPError as exc:
        raise MediaUnavailableError("Downloading from Twilio failed.") from exc
