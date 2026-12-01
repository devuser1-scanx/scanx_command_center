from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.integrations import inbox_store
from app.services import inbox, inbox_incoming

BASE = "https://cc-api.example.test"
TOKEN = "twilio-auth-token"
PATH = "/inbox/webhooks/twilio/incoming"
CHAT = "https://chat.googleapis.com/v1/spaces/test/messages"
N8N = "https://n8n.example.test/webhook"
PHONE = "+14695550187"
CONV_ID = "14695550187"


class FakeStore:
    def __init__(self) -> None:
        self.recorded: dict[str, dict[str, Any]] = {}
        self.fail = False

    def record_inbound(self, conversation_id: str, **kwargs: Any) -> bool:
        if self.fail:
            raise RuntimeError("firestore down")

        key = f"{conversation_id}/{kwargs['message_id']}"

        if key in self.recorded:
            return False

        self.recorded[key] = {"conversation_id": conversation_id, **kwargs}

        return True


class FakeHttp:
    """Records the Google Chat and n8n posts."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.fail_chat = False

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        self.posts.append({"url": url, **kwargs})
        code = 500 if (self.fail_chat and url == CHAT) else 200

        return httpx.Response(code, request=httpx.Request("POST", url))

    def to(self, prefix: str) -> list[dict[str, Any]]:
        return [post for post in self.posts if post["url"].startswith(prefix)]


@pytest.fixture(autouse=True)
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "twilio_auth_token", TOKEN)
    monkeypatch.setattr(settings, "public_api_base_url", BASE)
    monkeypatch.setattr(settings, "gchat_webhook_inbox", CHAT)
    monkeypatch.setattr(settings, "n8n_webhook_base_url", N8N)
    monkeypatch.setattr(settings, "frontend_base_url", "https://cc.example.test/")
    monkeypatch.setattr(inbox, "_patient_names", lambda phones: {"4695550187": "Maria <Lopez>"})


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    monkeypatch.setattr(inbox_store, "record_inbound", fake.record_inbound)

    return fake


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> FakeHttp:
    fake = FakeHttp()
    monkeypatch.setattr(inbox_incoming.httpx, "post", fake.post)

    return fake


def sign(params: dict[str, str]) -> str:
    signed = f"{BASE}{PATH}" + "".join(f"{key}{params[key]}" for key in sorted(params))

    return base64.b64encode(
        hmac.new(TOKEN.encode(), signed.encode(), hashlib.sha1).digest()
    ).decode()


def post(client: TestClient, params: dict[str, str], *, signature: str | None = None):
    return client.post(
        PATH,
        data=params,
        headers={"X-Twilio-Signature": signature if signature is not None else sign(params)},
    )


def twilio_form(**extra: str) -> dict[str, str]:
    return {
        "MessageSid": "SM001",
        "From": PHONE,
        "To": "+14698046999",
        "Body": "Hi, can I come earlier?",
        "NumMedia": "0",
        **extra,
    }


def test_a_text_is_saved_and_the_team_is_alerted(
    client: TestClient, store: FakeStore, http: FakeHttp
) -> None:
    response = post(client, twilio_form())

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/xml")
    assert "<Response></Response>" in response.text

    saved = store.recorded[f"{CONV_ID}/SM001"]
    assert saved["patient_phone"] == PHONE
    assert saved["business_phone"] == "+14698046999"
    assert saved["last_message"] == "Hi, can I come earlier?"
    assert saved["message"] == {
        "sid": "SM001",
        "direction": "inbound",
        "body": "Hi, can I come earlier?",
        "from": PHONE,
        "to": "+14698046999",
        "mediaUrl": None,
        "media": [],
        "status": "received",
    }

    (chat,) = http.to(CHAT)
    widgets = chat["json"]["cardsV2"][0]["card"]["sections"][0]["widgets"]
    texts = [widget["textParagraph"]["text"] for widget in widgets[:3]]
    # Names and messages are escaped: they come from outside.
    assert texts[0] == "<b>Patient Name:</b> Maria &lt;Lopez&gt;"
    assert texts[1] == f"<b>Patient Phone:</b> {PHONE}"
    assert texts[2] == "<b>Message:</b> Hi, can I come earlier?"
    button = widgets[3]["buttonList"]["buttons"][0]
    assert button["onClick"]["openLink"]["url"] == (
        f"https://cc.example.test/messages?conversation={CONV_ID}"
    )

    assert http.to(N8N) == []


@pytest.mark.parametrize("body", ["CONFIRM", "  reschedule \n"])
def test_confirm_and_reschedule_are_passed_on_to_n8n(
    client: TestClient, store: FakeStore, http: FakeHttp, body: str
) -> None:
    form = twilio_form(Body=body)

    assert post(client, form).status_code == 200

    (forward,) = http.to(N8N)
    assert forward["url"] == f"{N8N}/sms-inbound"
    assert forward["data"] == form


def test_rcs_sender_prefix_is_removed(client: TestClient, store: FakeStore, http: FakeHttp) -> None:
    assert post(client, twilio_form(From=f"rcs:{PHONE}")).status_code == 200

    saved = store.recorded[f"{CONV_ID}/SM001"]
    assert saved["patient_phone"] == PHONE
    assert saved["message"]["from"] == PHONE


def test_every_attachment_is_kept(client: TestClient, store: FakeStore, http: FakeHttp) -> None:
    form = twilio_form(
        Body="",
        NumMedia="2",
        MediaUrl0="https://api.twilio.com/media/ME1",
        MediaContentType0="image/jpeg",
        MediaUrl1="https://api.twilio.com/media/ME2",
        MediaContentType1="application/pdf",
    )

    assert post(client, form).status_code == 200

    saved = store.recorded[f"{CONV_ID}/SM001"]
    assert saved["last_message"] == "📎 Attachment"
    assert saved["message"]["mediaUrl"] == "https://api.twilio.com/media/ME1"
    assert saved["message"]["media"] == [
        {"url": "https://api.twilio.com/media/ME1", "contentType": "image/jpeg"},
        {"url": "https://api.twilio.com/media/ME2", "contentType": "application/pdf"},
    ]


def test_a_retried_message_is_not_saved_or_alerted_twice(
    client: TestClient, store: FakeStore, http: FakeHttp
) -> None:
    form = twilio_form()

    assert post(client, form).status_code == 200
    assert post(client, form).status_code == 200

    assert len(store.recorded) == 1
    assert len(http.to(CHAT)) == 1


def test_forged_or_unsigned_requests_are_rejected(
    client: TestClient, store: FakeStore, http: FakeHttp
) -> None:
    assert post(client, twilio_form(), signature="forged").status_code == 403
    assert client.post(PATH, data=twilio_form()).status_code == 403

    # Signed for other content: changing the message breaks the signature.
    tampered = twilio_form(Body="Changed")
    assert post(client, tampered, signature=sign(twilio_form())).status_code == 403

    assert store.recorded == {}
    assert http.posts == []


def test_a_message_that_cannot_be_saved_answers_an_error(
    client: TestClient, store: FakeStore, http: FakeHttp
) -> None:
    store.fail = True

    # An error lets Twilio try its fallback URL (the standalone Inbox, during the move).
    assert post(client, twilio_form()).status_code == 500
    assert http.posts == []


def test_a_failed_alert_does_not_lose_the_message(
    client: TestClient, store: FakeStore, http: FakeHttp
) -> None:
    http.fail_chat = True

    assert post(client, twilio_form(Body="CONFIRM")).status_code == 200
    assert f"{CONV_ID}/SM001" in store.recorded
    # n8n still gets the reply.
    assert len(http.to(N8N)) == 1


def test_without_a_chat_space_the_message_is_still_saved(
    client: TestClient, store: FakeStore, http: FakeHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "gchat_webhook_inbox", None)

    assert post(client, twilio_form()).status_code == 200
    assert f"{CONV_ID}/SM001" in store.recorded
    assert http.to(CHAT) == []


def test_a_message_without_a_sender_is_acknowledged_and_ignored(
    client: TestClient, store: FakeStore, http: FakeHttp
) -> None:
    assert post(client, twilio_form(From="")).status_code == 200
    assert store.recorded == {}
