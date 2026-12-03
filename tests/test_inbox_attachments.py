from __future__ import annotations

from typing import Any

import httpx
import pytest
from conftest import ensure_role
from fastapi.testclient import TestClient
from fax_portal_helpers import auth_headers, make_user
from sqlalchemy.orm import Session

from app.core.config import settings
from app.integrations import inbox_media_storage, inbox_store, twilio_media
from app.services import inbox

CONV_ID = "14695550187"
MSG_ID = "MM0001"
TWILIO_URL = "https://api.twilio.com/2010-04-01/Accounts/ACtest/Messages/MM0001/Media/ME1"
BUCKET = "scanx-inbox-attachments"
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


def path(index: int = 0) -> str:
    return f"/inbox/conversations/{CONV_ID}/messages/{MSG_ID}/media/{index}"


class FakeStore:
    def __init__(self) -> None:
        self.messages: dict[tuple[str, str], dict[str, Any]] = {}
        self.media_updates: list[list[dict[str, Any]]] = []

    def get_message(self, conversation_id: str, message_id: str) -> dict[str, Any] | None:
        return self.messages.get((conversation_id, message_id))

    def set_media(self, conversation_id: str, message_id: str, media: list[dict[str, Any]]) -> None:
        self.media_updates.append(media)
        self.messages[(conversation_id, message_id)]["media"] = media

    def list_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        return [m for (c, _), m in self.messages.items() if c == conversation_id]


class FakeBucket:
    def __init__(self) -> None:
        self.files: dict[str, tuple[bytes, str]] = {}
        self.fail_write = False

    def read(self, path: str) -> tuple[bytes, str | None] | None:
        return self.files.get(path)

    def write(self, path: str, content: bytes, content_type: str) -> None:
        if self.fail_write:
            raise RuntimeError("bucket unavailable")

        self.files[path] = (content, content_type)


class FakeTwilio:
    def __init__(self) -> None:
        self.files: dict[str, tuple[bytes, str | None]] = {TWILIO_URL: (PNG, "image/png")}
        self.calls: list[str] = []
        self.error: Exception | None = None

    def download(self, url: str, max_bytes: int) -> tuple[bytes, str | None]:
        self.calls.append(url)

        if self.error:
            raise self.error

        return self.files[url]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()

    for name in ("get_message", "set_media", "list_messages"):
        monkeypatch.setattr(inbox_store, name, getattr(fake, name))

    return fake


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> FakeBucket:
    fake = FakeBucket()
    monkeypatch.setattr(settings, "inbox_media_bucket", BUCKET)
    monkeypatch.setattr(inbox_media_storage, "read", fake.read)
    monkeypatch.setattr(inbox_media_storage, "write", fake.write)

    return fake


@pytest.fixture
def twilio(monkeypatch: pytest.MonkeyPatch) -> FakeTwilio:
    fake = FakeTwilio()
    monkeypatch.setattr(twilio_media, "download", fake.download)

    return fake


@pytest.fixture(autouse=True)
def no_patient_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inbox, "_patient_names", lambda phones: {})


@pytest.fixture
def headers(client: TestClient, db_session: Session) -> dict[str, str]:
    return auth_headers(client, make_user(db_session, "sales"))


def inbound(**fields: Any) -> dict[str, Any]:
    return {"id": MSG_ID, "direction": "inbound", "body": "", **fields}


# ---------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------


def test_messages_list_their_attachments(
    client: TestClient, headers: dict[str, str], store: FakeStore
) -> None:
    store.messages[(CONV_ID, MSG_ID)] = inbound(
        media=[
            {"url": TWILIO_URL, "contentType": "image/png"},
            {"url": TWILIO_URL + "2", "contentType": "application/pdf"},
        ],
        mediaUrl=TWILIO_URL,
    )
    store.messages[(CONV_ID, "SMold")] = inbound(id="SMold", mediaUrl=TWILIO_URL)
    store.messages[(CONV_ID, "SMtext")] = inbound(id="SMtext", body="Hi")

    items = client.get(f"/inbox/conversations/{CONV_ID}/messages", headers=headers).json()["items"]
    media = {item["id"]: item["media"] for item in items}

    assert media[MSG_ID] == [
        {"index": 0, "content_type": "image/png"},
        {"index": 1, "content_type": "application/pdf"},
    ]
    # Saved by the standalone Inbox: one attachment, type not known yet.
    assert media["SMold"] == [{"index": 0, "content_type": None}]
    assert media["SMtext"] == []


# ---------------------------------------------------------------------
# Opening
# ---------------------------------------------------------------------


def test_the_first_view_fetches_from_twilio_and_keeps_a_copy(
    client: TestClient,
    headers: dict[str, str],
    store: FakeStore,
    bucket: FakeBucket,
    twilio: FakeTwilio,
) -> None:
    store.messages[(CONV_ID, MSG_ID)] = inbound(
        media=[{"url": TWILIO_URL, "contentType": "image/png"}]
    )

    first = client.get(path(), headers=headers)

    assert first.status_code == 200
    assert first.content == PNG
    assert first.headers["content-type"] == "image/png"
    assert first.headers["content-disposition"] == 'inline; filename="attachment-1.png"'
    assert first.headers["x-content-type-options"] == "nosniff"
    assert bucket.files[f"{CONV_ID}/{MSG_ID}/0"] == (PNG, "image/png")
    assert store.media_updates[-1] == [
        {
            "url": TWILIO_URL,
            "contentType": "image/png",
            "path": f"{CONV_ID}/{MSG_ID}/0",
            "size": len(PNG),
        }
    ]

    # Later views read the copy; Twilio is not asked again.
    second = client.get(path(), headers=headers)

    assert second.status_code == 200 and second.content == PNG
    assert twilio.calls == [TWILIO_URL]


def test_a_standalone_inbox_message_is_opened_and_its_type_learned(
    client: TestClient,
    headers: dict[str, str],
    store: FakeStore,
    bucket: FakeBucket,
    twilio: FakeTwilio,
) -> None:
    store.messages[(CONV_ID, MSG_ID)] = inbound(mediaUrl=TWILIO_URL)

    response = client.get(path(), headers=headers)

    assert response.status_code == 200 and response.content == PNG
    saved = store.messages[(CONV_ID, MSG_ID)]["media"]
    assert saved[0]["contentType"] == "image/png" and saved[0]["path"] == f"{CONV_ID}/{MSG_ID}/0"


def test_without_a_bucket_files_come_from_twilio_each_time(
    client: TestClient,
    headers: dict[str, str],
    store: FakeStore,
    twilio: FakeTwilio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "inbox_media_bucket", None)
    store.messages[(CONV_ID, MSG_ID)] = inbound(
        media=[{"url": TWILIO_URL, "contentType": "image/png"}]
    )

    assert client.get(path(), headers=headers).status_code == 200
    assert client.get(path(), headers=headers).status_code == 200
    assert len(twilio.calls) == 2 and store.media_updates == []


def test_a_failed_copy_still_shows_the_file(
    client: TestClient,
    headers: dict[str, str],
    store: FakeStore,
    bucket: FakeBucket,
    twilio: FakeTwilio,
) -> None:
    bucket.fail_write = True
    store.messages[(CONV_ID, MSG_ID)] = inbound(
        media=[{"url": TWILIO_URL, "contentType": "image/png"}]
    )

    response = client.get(path(), headers=headers)

    assert response.status_code == 200 and response.content == PNG
    assert store.media_updates == []


@pytest.mark.parametrize("content_type", ["text/html", "image/svg+xml", "application/zip", None])
def test_files_that_could_run_in_the_page_are_only_downloaded(
    client: TestClient,
    headers: dict[str, str],
    store: FakeStore,
    bucket: FakeBucket,
    twilio: FakeTwilio,
    content_type: str | None,
) -> None:
    twilio.files[TWILIO_URL] = (b"<script>alert(1)</script>", content_type)
    store.messages[(CONV_ID, MSG_ID)] = inbound(media=[{"url": TWILIO_URL, "contentType": None}])

    response = client.get(path(), headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].startswith("attachment;")


def test_large_and_unavailable_files_say_so(
    client: TestClient,
    headers: dict[str, str],
    store: FakeStore,
    bucket: FakeBucket,
    twilio: FakeTwilio,
) -> None:
    store.messages[(CONV_ID, MSG_ID)] = inbound(
        media=[{"url": TWILIO_URL, "contentType": "video/mp4"}]
    )

    twilio.error = twilio_media.MediaTooLargeError()
    large = client.get(path(), headers=headers)
    assert large.status_code == 413
    assert "10 MB" in large.json()["detail"]

    twilio.error = twilio_media.MediaUnavailableError("gone")
    assert client.get(path(), headers=headers).status_code == 502


@pytest.mark.parametrize(
    "url",
    [
        f"/inbox/conversations/{CONV_ID}/messages/{MSG_ID}/media/1",
        f"/inbox/conversations/{CONV_ID}/messages/{MSG_ID}/media/-1",
        f"/inbox/conversations/{CONV_ID}/messages/MMother/media/0",
        f"/inbox/conversations/{CONV_ID}/messages/bad.id/media/0",
        f"/inbox/conversations/__x__/messages/{MSG_ID}/media/0",
    ],
)
def test_unknown_attachments_are_not_found(
    client: TestClient,
    headers: dict[str, str],
    store: FakeStore,
    bucket: FakeBucket,
    twilio: FakeTwilio,
    url: str,
) -> None:
    store.messages[(CONV_ID, MSG_ID)] = inbound(
        media=[{"url": TWILIO_URL, "contentType": "image/png"}]
    )

    assert client.get(url, headers=headers).status_code == 404
    assert twilio.calls == []


def test_opening_needs_the_messages_view_permission(
    client: TestClient, db_session: Session, store: FakeStore, twilio: FakeTwilio
) -> None:
    ensure_role(db_session, code="nobody", name="Nobody")
    db_session.commit()
    store.messages[(CONV_ID, MSG_ID)] = inbound(
        media=[{"url": TWILIO_URL, "contentType": "image/png"}]
    )

    assert (
        client.get(
            path(), headers=auth_headers(client, make_user(db_session, "nobody"))
        ).status_code
        == 403
    )
    assert client.get(path()).status_code in {401, 403}
    assert twilio.calls == []


# ---------------------------------------------------------------------
# Downloading from Twilio
# ---------------------------------------------------------------------


@pytest.fixture
def twilio_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "twilio_account_sid", "ACtest")
    monkeypatch.setattr(settings, "twilio_auth_token", "secret-token")


def test_downloads_ask_twilio_with_credentials_and_drop_them_on_the_redirect(
    twilio_credentials: None,
) -> None:
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization")))

        if request.url.host == "api.twilio.com":
            return httpx.Response(307, headers={"location": "https://media.twiliocdn.example/f"})

        return httpx.Response(200, content=PNG, headers={"content-type": "image/png; q=1"})

    content, content_type = twilio_media.download(
        TWILIO_URL, 1024, transport=httpx.MockTransport(handler)
    )

    assert (content, content_type) == (PNG, "image/png")
    assert seen[0][0] == "api.twilio.com" and seen[0][1] and seen[0][1].startswith("Basic ")
    # The file storage never sees the account's credentials.
    assert seen[1] == ("media.twiliocdn.example", None)


def test_downloads_stop_past_the_size_limit(twilio_credentials: None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 2048)

    with pytest.raises(twilio_media.MediaTooLargeError):
        twilio_media.download(TWILIO_URL, 1024, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/Media/ME1",
        "http://api.twilio.com/Media/ME1",
        "https://api.twilio.com.evil.example/Media/ME1",
        "file:///etc/passwd",
    ],
)
def test_only_twilio_is_ever_asked(twilio_credentials: None, url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("no request may be made")

    with pytest.raises(twilio_media.MediaUnavailableError):
        twilio_media.download(url, 1024, transport=httpx.MockTransport(handler))


def test_a_twilio_error_is_reported(twilio_credentials: None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    with pytest.raises(twilio_media.MediaUnavailableError):
        twilio_media.download(TWILIO_URL, 1024, transport=httpx.MockTransport(handler))
