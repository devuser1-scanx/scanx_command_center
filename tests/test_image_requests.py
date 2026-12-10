from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.config import settings
from app.integrations import notification_service_client as client_mod
from app.integrations.notification_service_client import (
    METADATA_IDENTITY_URL,
    ImageRequestError,
    request_images_card,
)
from app.services import image_requests as svc

BASE = "https://notify.test"
POSTED = {
    "status": "posted",
    "delivery_id": 12,
    "appointment_id": "1823748533",
    "patient": "Test_notify_1 TEST",
    "card_posted_at": "2026-12-10T12:37:05.123456+00:00",
}


class FakeHttp:
    """Stands in for httpx.get (metadata server) and httpx.post (the service)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.gets: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.token_error: Exception | None = None
        self.post_error: Exception | None = None
        self.status_code = 201
        self.body: Any = POSTED

        monkeypatch.setattr(client_mod.httpx, "get", self._get)
        monkeypatch.setattr(client_mod.httpx, "post", self._post)

    def _get(self, url: str, **kwargs: Any) -> httpx.Response:
        self.gets.append({"url": url, **kwargs})

        if self.token_error:
            raise self.token_error

        return httpx.Response(200, text="id-token-123\n", request=httpx.Request("GET", url))

    def _post(self, url: str, **kwargs: Any) -> httpx.Response:
        self.posts.append({"url": url, **kwargs})

        if self.post_error:
            raise self.post_error

        return httpx.Response(self.status_code, json=self.body, request=httpx.Request("POST", url))


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> FakeHttp:
    monkeypatch.setattr(settings, "notification_service_url", BASE + "/")
    return FakeHttp(monkeypatch)


# --- client -----------------------------------------------------------------


def test_posts_with_a_google_id_token_for_the_service_audience(http: FakeHttp) -> None:
    result = request_images_card("1823748533", "Sam Staff")

    [get] = http.gets
    assert get["url"] == METADATA_IDENTITY_URL
    assert get["params"] == {"audience": BASE, "format": "full"}
    assert get["headers"] == {"Metadata-Flavor": "Google"}

    [post] = http.posts
    assert post["url"] == f"{BASE}/requests/images"
    assert post["json"] == {"appointment_id": "1823748533", "requested_by": "Sam Staff"}
    assert post["headers"] == {"Authorization": "Bearer id-token-123"}
    assert post["timeout"] == 45.0

    assert result.status == "posted"
    assert result.delivery_id == 12
    assert result.patient == "Test_notify_1 TEST"


def test_already_open_is_a_success(http: FakeHttp) -> None:
    http.status_code = 200
    http.body = {**POSTED, "status": "already_open"}

    assert request_images_card("1823748533", None).status == "already_open"


def test_unconfigured_is_503_and_calls_nothing(
    monkeypatch: pytest.MonkeyPatch, http: FakeHttp
) -> None:
    monkeypatch.setattr(settings, "notification_service_url", None)

    with pytest.raises(ImageRequestError) as exc:
        request_images_card("1", None)

    assert exc.value.status_code == 503
    assert http.gets == [] and http.posts == []


def test_no_metadata_server_is_503(http: FakeHttp) -> None:
    http.token_error = httpx.ConnectError("no metadata server")

    with pytest.raises(ImageRequestError) as exc:
        request_images_card("1", None)

    assert exc.value.status_code == 503
    assert http.posts == []


def test_unreachable_service_is_503(http: FakeHttp) -> None:
    http.post_error = httpx.ReadTimeout("slow")

    with pytest.raises(ImageRequestError) as exc:
        request_images_card("1", None)

    assert exc.value.status_code == 503


@pytest.mark.parametrize(
    ("code", "detail"),
    [
        (404, "Appointment 999 wasn't found in Acuity."),
        (409, "Appointment 5 is canceled."),
        (502, "Google Chat didn't accept the card. Try again."),
        (503, "Couldn't reach Acuity. Try again."),
    ],
)
def test_staff_facing_errors_pass_their_detail_through(
    code: int, detail: str, http: FakeHttp
) -> None:
    http.status_code = code
    http.body = {"detail": detail}

    with pytest.raises(ImageRequestError) as exc:
        request_images_card("1", None)

    assert exc.value.status_code == code
    assert exc.value.message == detail


@pytest.mark.parametrize("code", [401, 403, 422, 500])
def test_configuration_errors_hide_the_upstream_detail(code: int, http: FakeHttp) -> None:
    http.status_code = code
    http.body = {"detail": "caller x@y.iam.gserviceaccount.com not allowed"}

    with pytest.raises(ImageRequestError) as exc:
        request_images_card("1", None)

    assert exc.value.status_code == 502
    assert "gserviceaccount" not in exc.value.message


# --- service ----------------------------------------------------------------


class FakeSession:
    def __init__(self) -> None:
        self.committed = 0

    def commit(self) -> None:
        self.committed += 1


ACTOR = SimpleNamespace(id=5, first_name="Sam", last_name="Staff")


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    monkeypatch.setattr(svc, "record_user_activity", lambda db, **k: entries.append(k))
    return entries


def _request(appointment_id: str = "1823748533", db: FakeSession | None = None) -> Any:
    return svc.request_sonographer_images(
        db or FakeSession(),  # type: ignore[arg-type]
        appointment_id=appointment_id,
        actor=ACTOR,  # type: ignore[arg-type]
        ip_address="203.0.113.9",
        user_agent="pytest",
    )


def test_service_sends_the_staff_name_and_audits(
    http: FakeHttp, audit: list[dict[str, Any]]
) -> None:
    db = FakeSession()

    result = _request(db=db)

    assert http.posts[0]["json"]["requested_by"] == "Sam Staff"
    assert result.status == "posted"
    assert result.appointment_id == "1823748533"
    [entry] = audit
    assert entry["action"] == "patient.image_request_sent"
    assert entry["resource_id"] == "1823748533"
    assert entry["details"]["status"] == "posted"
    assert db.committed == 1


@pytest.mark.parametrize("bad_id", ["APPT-1", "", "1" * 65, "12 34"])
def test_service_refuses_a_non_acuity_id_without_calling_out(
    bad_id: str, http: FakeHttp, audit: list[dict[str, Any]]
) -> None:
    with pytest.raises(HTTPException) as exc:
        _request(bad_id)

    assert exc.value.status_code == 422
    assert http.gets == [] and http.posts == [] and audit == []


def test_service_maps_errors_and_does_not_audit_them(
    http: FakeHttp, audit: list[dict[str, Any]]
) -> None:
    http.status_code = 409
    http.body = {"detail": "Appointment 5 is canceled."}

    with pytest.raises(HTTPException) as exc:
        _request()

    assert exc.value.status_code == 409
    assert exc.value.detail == "Appointment 5 is canceled."
    assert audit == []


# --- route ------------------------------------------------------------------


def test_route_requires_login(client: TestClient) -> None:
    assert client.post("/patients/1823748533/image-request").status_code == 401


@pytest.mark.parametrize(
    ("headers_fixture", "upstream_status", "expected"),
    [
        ("admin_auth_headers", "posted", 201),
        ("sonographer_auth_headers", "already_open", 200),
    ],
)
def test_route_is_open_to_patient_roles_and_mirrors_the_status(
    headers_fixture: str,
    upstream_status: str,
    expected: int,
    client: TestClient,
    http: FakeHttp,
    audit: list[dict[str, Any]],
    request: pytest.FixtureRequest,
) -> None:
    # The audit write is stubbed: TestClient's host "testclient" is not a
    # valid inet for cc_user_activity_audit.ip_address.
    http.body = {**POSTED, "status": upstream_status}
    headers = request.getfixturevalue(headers_fixture)

    response = client.post("/patients/1823748533/image-request", headers=headers)

    assert len(audit) == 1
    assert response.status_code == expected
    assert response.json()["status"] == upstream_status
    assert response.json()["delivery_id"] == 12
