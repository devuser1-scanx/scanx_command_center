from __future__ import annotations

import base64
import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from fastapi.testclient import TestClient
from fax_portal_helpers import add_clinic_and_exam, auth_headers, make_card, make_user
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.integrations import signed_urls
from app.integrations.twilio_client import TwilioSendResult
from app.models.fax_portal import (
    CCFpActivityLog,
    CCFpAcuityAppointmentType,
    CCFpMessageLog,
    CCFpReferralExam,
)
from app.services import fax_portal_booking, fax_portal_case, fax_portal_messages
from app.services import fax_portal_prefill_link as prefill

PHONE = "+12145550187"
BASE = "https://api.example.test"
SCHEDULING_URL = "https://app.acuityscheduling.com/schedule.php?owner=1&appointmentType=9"
ACUITY_PAGE = "https://app.acuityscheduling.com/schedule.php"
DOB = date(1985, 3, 14)


@pytest.fixture
def staff(db_session: Session) -> Any:
    return make_user(db_session, "sales")


@pytest.fixture(autouse=True)
def setup(monkeypatch: pytest.MonkeyPatch) -> None:
    # Real time must not decide whether texts can go out, and the booking link
    # never asks the real Acuity API for its forms.
    monkeypatch.setattr(fax_portal_case, "text_window_open", lambda now=None: True)
    monkeypatch.setattr(fax_portal_booking, "list_forms", lambda: [])
    monkeypatch.setattr(fax_portal_booking, "_forms_cache", None)
    monkeypatch.setattr(settings, "public_api_base_url", BASE)
    # No card template unless a test asks for one, whatever the local setup has.
    monkeypatch.setattr(settings, "twilio_rcs_card_content_sid", None)
    for key in ("fibroscan", "thyroid", "abdominal", "transvaginal"):
        monkeypatch.setattr(settings, f"twilio_rcs_card_content_sid_{key}", None)


class FakeTwilio:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, *, to: str, body: str, status_callback: str | None = None
    ) -> TwilioSendResult:
        self.calls.append({"to": to, "body": body})

        return TwilioSendResult(message_sid=f"SM{len(self.calls):032d}", from_number="+14695550100")


@pytest.fixture
def twilio(monkeypatch: pytest.MonkeyPatch) -> FakeTwilio:
    fake = FakeTwilio()
    monkeypatch.setattr(fax_portal_messages, "send_sms", fake)

    return fake


class FakeContent:
    """Stands in for Twilio's Content Template send (the RCS card)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> TwilioSendResult:
        self.calls.append(kwargs)

        return TwilioSendResult(message_sid="SM" + "1" * 32, from_number="rcs:scanx_agent")


@pytest.fixture
def content(monkeypatch: pytest.MonkeyPatch) -> FakeContent:
    fake = FakeContent()
    monkeypatch.setattr(fax_portal_messages, "send_content_message", fake)
    monkeypatch.setattr(settings, "twilio_rcs_card_content_sid", "HX" + "a" * 32)
    monkeypatch.setattr(
        signed_urls, "get_signed_media_url", lambda path: f"https://images.test/{path}"
    )

    return fake


def ready_card(db: Session, *, exam: str | None = None, **kwargs: Any):
    kwargs.setdefault("status", "ready_for_contact")
    kwargs.setdefault("first_name", "Maria")
    kwargs.setdefault("last_name", "Lopez")
    kwargs.setdefault("gender", "Female")
    kwargs.setdefault("dob", DOB)
    kwargs.setdefault("email", "maria@example.com")
    kwargs.setdefault("phone", "(214) 555-0187")
    kwargs.setdefault("phone_e164", PHONE)
    card = make_card(db, **kwargs)
    add_clinic_and_exam(db, card)
    db.execute(CCFpAcuityAppointmentType.__table__.update().values(scheduling_url=SCHEDULING_URL))

    if exam is not None:
        db.execute(
            update(CCFpReferralExam)
            .where(CCFpReferralExam.referral_id == card.id)
            .values(appointment_type=exam)
        )

    db.commit()

    return card


def draft(client: TestClient, user: Any, card: Any, **params: str) -> dict[str, Any]:
    response = client.get(
        f"/fax-portal/referrals/{card.id}/prefill-link",
        params=params,
        headers=auth_headers(client, user),
    )
    assert response.status_code == 200, response.text

    return response.json()


def send(client: TestClient, user: Any, card: Any, **body: str):
    return client.post(
        f"/fax-portal/referrals/{card.id}/prefill-link",
        json=body or None,
        headers=auth_headers(client, user),
    )


def case(client: TestClient, user: Any, card: Any) -> dict[str, Any]:
    return client.get(
        f"/fax-portal/referrals/{card.id}/case", headers=auth_headers(client, user)
    ).json()


# ---------------------------------------------------------------------
# What the agent sees and what is sent
# ---------------------------------------------------------------------


def test_the_draft_shows_the_text_without_a_real_link_or_the_physician(
    client: TestClient, db_session: Session, staff: Any
) -> None:
    card = ready_card(db_session, physician_name="Dr. Whitaker")

    result = draft(client, staff, card)

    assert result["blocked_reason"] is None and result["as_card"] is False
    assert "Hi Maria," in result["message"] and "Whitaker" not in result["message"]
    assert "[personal link]" in result["message"] and BASE not in result["message"]
    assert "expires in 7 days" in result["message"]


def test_sending_texts_the_link_but_never_keeps_or_shows_it(
    client: TestClient, db_session: Session, staff: Any, twilio: FakeTwilio
) -> None:
    card = ready_card(db_session)

    response = send(client, staff, card)

    assert response.status_code == 200, response.text
    [call] = twilio.calls
    assert call["to"] == PHONE
    assert f"{BASE}/fax-portal/book/" in call["body"] and "STOP" not in call["body"]
    # The text carries a token, never the details Acuity will be prefilled with.
    for private in ("Lopez", "maria@example.com", "2145550187"):
        assert private not in call["body"].split("book/")[1]

    logged = db_session.scalars(select(CCFpMessageLog)).one()
    assert "[personal link sent]" in logged.body and "/fax-portal/book/" not in logged.body
    assert "/fax-portal/book/" not in str(case(client, staff, card))
    actions = db_session.scalars(select(CCFpActivityLog.action)).all()
    assert "send_prefill_link" in actions


def test_links_logged_earlier_are_hidden_on_the_case(
    client: TestClient, db_session: Session, staff: Any
) -> None:
    card = ready_card(db_session)
    db_session.add(
        CCFpMessageLog(
            referral_id=card.id,
            direction="outbound",
            channel="sms",
            to_number=PHONE,
            body=f"Book here: {BASE}/fax-portal/book/abc.def.ghi Thanks.",
            status="sent",
        )
    )
    db_session.commit()

    detail = case(client, staff, card)

    assert detail["messages"][0]["body"] == "Book here: [personal link sent] Thanks."
    assert "abc.def.ghi" not in str(detail)


def test_the_link_goes_as_the_inbox_rcs_card_with_the_physician(
    client: TestClient, db_session: Session, staff: Any, twilio: FakeTwilio, content: FakeContent
) -> None:
    card = ready_card(db_session, exam="Abdominal Ultrasound", physician_name="Dr. Whitaker")

    preview = draft(client, staff, card)
    assert preview["as_card"] is True and preview["blocked_reason"] is None
    assert (preview["title"], preview["exam_key"]) == ("Ms.", "abdominal")
    assert preview["doctor_name"] == "Dr. Whitaker"
    for line in (
        "Book Your Abdominal Exam",
        "Patient: Ms. Maria Lopez",
        "Examination Ordered: Abdominal",
        "Ordering Doctor: Dr. Whitaker",
        "[Click here to book now]",
    ):
        assert line in preview["message"]

    response = send(client, staff, card)

    assert response.status_code == 200, response.text
    assert response.json()["channel"] == "rcs"
    assert twilio.calls == []
    [call] = content.calls
    assert call["to"] == PHONE and call["content_sid"] == "HX" + "a" * 32
    variables = call["content_variables"]
    # The Inbox card's six values, in its order.
    assert variables["1"] == "Ms." and variables["2"] == "Maria Lopez"
    assert variables["3"] == "Dr. Whitaker"
    assert variables["4"] == "https://images.test/sales/abdominal.jpg"
    assert variables["5"].startswith(f"{BASE}/fax-portal/book/")
    assert variables["6"] == "Abdominal"
    logged = db_session.scalars(select(CCFpMessageLog)).one()
    assert "[personal link sent]" in logged.body and "/fax-portal/book/" not in logged.body


def test_an_exam_with_its_own_inbox_template_uses_it(
    client: TestClient,
    db_session: Session,
    staff: Any,
    content: FakeContent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "twilio_rcs_card_content_sid_thyroid", "HX" + "b" * 32)
    card = ready_card(db_session, exam="Thyroid Ultrasound", physician_name="Whitaker")

    assert send(client, staff, card).status_code == 200
    [call] = content.calls
    assert call["content_sid"] == "HX" + "b" * 32
    # "Dr." is added when the referral does not have it.
    assert call["content_variables"]["3"] == "Dr. Whitaker"


@pytest.mark.parametrize(
    ("exam", "key"),
    [
        ("FibroScan / Liver Elastography", "fibroscan"),
        ("Liver Ultrasound", "liver"),
        ("Transabdominal Pelvic Ultrasound", "transabdominal"),
        ("Something Else", None),
    ],
)
def test_the_exam_picture_follows_the_exam_name(
    client: TestClient,
    db_session: Session,
    staff: Any,
    content: FakeContent,
    exam: str,
    key: str | None,
) -> None:
    card = ready_card(db_session, exam=exam)

    assert draft(client, staff, card)["exam_key"] == key


def test_the_card_needs_a_title_exam_and_doctor_the_agent_can_fill_in(
    client: TestClient, db_session: Session, staff: Any, content: FakeContent
) -> None:
    card = ready_card(db_session, gender=None, physician_name=None)
    full = {"title": "Mr.", "exam_key": "thyroid", "doctor_name": "Dr. Osei"}

    assert "Mr. or Ms." in draft(client, staff, card)["blocked_reason"]
    assert "exam" in draft(client, staff, card, title="Mr.")["blocked_reason"]
    assert "doctor" in draft(client, staff, card, title="Mr.", exam_key="thyroid")["blocked_reason"]
    assert send(client, staff, card).status_code == 422
    assert content.calls == []

    assert draft(client, staff, card, **full)["blocked_reason"] is None
    assert send(client, staff, card, **full).status_code == 200
    variables = content.calls[0]["content_variables"]
    assert (variables["1"], variables["3"], variables["6"]) == ("Mr.", "Dr. Osei", "Thyroid")


def test_a_doctor_name_cleared_by_the_agent_is_not_put_back(
    client: TestClient, db_session: Session, staff: Any, content: FakeContent
) -> None:
    card = ready_card(db_session, exam="Thyroid Ultrasound", physician_name="Dr. Whitaker")

    preview = draft(client, staff, card, doctor_name="")

    assert preview["doctor_name"] == "" and "doctor" in preview["blocked_reason"]


def test_nothing_is_sent_if_the_picture_cannot_be_loaded(
    client: TestClient,
    db_session: Session,
    staff: Any,
    content: FakeContent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(path: str) -> str:
        raise signed_urls.SignedUrlError("down")

    monkeypatch.setattr(signed_urls, "get_signed_media_url", broken)
    card = ready_card(db_session, exam="Thyroid Ultrasound", physician_name="Dr. Whitaker")

    response = send(client, staff, card)

    assert response.status_code == 502 and "picture" in response.json()["detail"]
    assert content.calls == []


@pytest.mark.parametrize(
    ("setting", "reason"),
    [("review", "Intake Review"), ("closed", "closed")],
)
def test_it_cannot_be_sent_for_cards_in_review_or_closed(
    client: TestClient,
    db_session: Session,
    staff: Any,
    twilio: FakeTwilio,
    setting: str,
    reason: str,
) -> None:
    card = ready_card(
        db_session, status="review_required" if setting == "review" else "appointment_booked"
    )

    assert reason in (draft(client, staff, card)["blocked_reason"] or "")
    assert send(client, staff, card).status_code == 422
    assert twilio.calls == []


def test_it_needs_the_public_address_and_a_deliverable_number(
    client: TestClient,
    db_session: Session,
    staff: Any,
    twilio: FakeTwilio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = ready_card(db_session)

    monkeypatch.setattr(settings, "public_api_base_url", None)
    assert "PUBLIC_API_BASE_URL" in draft(client, staff, card)["blocked_reason"]
    assert send(client, staff, card).status_code == 422

    monkeypatch.setattr(settings, "public_api_base_url", BASE)
    no_phone = ready_card(db_session, phone_e164=None, phone=None)
    assert "phone number" in draft(client, staff, no_phone)["blocked_reason"]
    assert twilio.calls == []


def test_only_portal_staff_can_send_it(
    client: TestClient, db_session: Session, twilio: FakeTwilio
) -> None:
    card = ready_card(db_session)
    outsider = make_user(db_session, "sonographer")

    assert send(client, outsider, card).status_code == 403
    assert twilio.calls == []


# ---------------------------------------------------------------------
# What the patient's tap does
# ---------------------------------------------------------------------


def open_link(client: TestClient, token: str):
    return client.get(f"/fax-portal/book/{token}", follow_redirects=False)


def post(client: TestClient, token: str, **data: str):
    return client.post(f"/fax-portal/book/{token}", data=data, follow_redirects=False)


def enter_dob(client: TestClient, token: str, dob: date = DOB):
    return post(client, token, dob=dob.strftime("%m-%d-%Y"))


def proof_from(response: Any) -> str:
    found = re.search(r"name='verified' value='([^']+)'", response.text)

    return found.group(1) if found else ""


def answer(client: TestClient, token: str, consent: str):
    """The patient's tap after passing the date of birth check."""
    proof = proof_from(enter_dob(client, token))

    return post(client, token, consent=consent, verified=proof)


def consents(db: Session) -> list[str]:
    return list(
        db.scalars(
            select(CCFpActivityLog.action).where(CCFpActivityLog.action.like("prefill_consent_%"))
        )
    )


def test_opening_the_link_only_asks_for_consent(client: TestClient, db_session: Session) -> None:
    card = ready_card(db_session)

    response = open_link(client, prefill.make_token(card.id))

    assert response.status_code == 200 and "location" not in response.headers
    assert "Fill in your booking form for you?" not in response.text
    assert "ScanX Health requests your authorization to prefill" in response.text
    assert ">Yes</button>" in response.text and "fill it in myself" in response.text
    # The next steps, in order.
    assert "Next Steps" in response.text
    steps = [
        "Select date and time",
        "Review appointment form",
        "Complete Payment",
    ]
    positions = [response.text.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "Link expires in 7 days." in response.text
    # Nothing about the patient on a page anyone with the link can open.
    for private in ("Maria", "Lopez", "maria@example.com", "2145550187"):
        assert private not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    # The page's own styles are allowed through the API's security headers.
    assert "style-src 'unsafe-inline'" in response.headers["content-security-policy"]
    assert consents(db_session) == []


def test_yes_opens_acuity_with_the_details_filled_in(
    client: TestClient, db_session: Session, staff: Any
) -> None:
    card = ready_card(db_session)

    response = answer(client, prefill.make_token(card.id), "yes")

    assert response.status_code == 303
    assert response.headers["referrer-policy"] == "no-referrer"
    target = urlsplit(response.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == ACUITY_PAGE
    query = parse_qs(target.query)
    assert query["firstName"] == ["Maria"] and query["lastName"] == ["Lopez"]
    assert query["email"] == ["maria@example.com"] and query["appointmentType"] == ["9"]
    assert query["calendarID"] == [str(card.acuity_calendar_id)]
    assert consents(db_session) == ["prefill_consent_yes"]
    titles = [event["title"] for event in case(client, staff, card)["timeline"]]
    assert "Patient agreed to prefill" in titles


def test_no_opens_acuity_with_only_the_exam_and_clinic(
    client: TestClient, db_session: Session, staff: Any
) -> None:
    card = ready_card(db_session)

    response = answer(client, prefill.make_token(card.id), "no")

    assert response.status_code == 303
    target = urlsplit(response.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == ACUITY_PAGE
    assert parse_qs(target.query) == {
        "owner": ["1"],
        "appointmentType": ["9"],
        "calendarID": [str(card.acuity_calendar_id)],
    }
    assert consents(db_session) == ["prefill_consent_no"]
    titles = [event["title"] for event in case(client, staff, card)["timeline"]]
    assert "Patient declined prefill" in titles


def test_anything_but_yes_or_no_asks_again(client: TestClient, db_session: Session) -> None:
    card = ready_card(db_session)

    response = answer(client, prefill.make_token(card.id), "maybe")

    assert response.status_code == 200 and "location" not in response.headers
    assert consents(db_session) == []


@pytest.mark.parametrize(
    "bad",
    ["not-a-token", jwt.encode({"r": 1}, "x" * 40, algorithm="HS256")],
)
def test_a_made_up_or_forged_link_is_refused(client: TestClient, bad: str) -> None:
    for response in (open_link(client, bad), answer(client, bad, "yes")):
        assert response.status_code == 410 and "not valid" in response.text


def test_an_expired_link_is_refused(client: TestClient, db_session: Session) -> None:
    card = ready_card(db_session)
    old = prefill.make_token(card.id, now=datetime.now(UTC) - timedelta(days=8))

    for response in (open_link(client, old), answer(client, old, "yes")):
        assert response.status_code == 410 and "expired" in response.text


def test_a_login_token_cannot_be_used_as_a_booking_link(
    client: TestClient, db_session: Session
) -> None:
    card = ready_card(db_session)
    other = jwt.encode(
        {"r": card.id, "exp": datetime.now(UTC) + timedelta(days=1), "typ": "access"},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )

    assert open_link(client, other).status_code == 410


@pytest.mark.parametrize("status", ["appointment_booked", "didnt_respond", "not_referral"])
def test_the_link_stops_working_once_the_referral_is_closed(
    client: TestClient, db_session: Session, status: str
) -> None:
    card = ready_card(db_session, status=status)
    token = prefill.make_token(card.id)

    for response in (open_link(client, token), answer(client, token, "yes")):
        assert response.status_code == 410 and "already complete" in response.text
    assert consents(db_session) == []


# ---------------------------------------------------------------------
# The date of birth check
# ---------------------------------------------------------------------


def locked(response: Any) -> bool:
    return response.text.count(" disabled>") == 2


def test_yes_and_no_are_locked_until_the_date_of_birth_matches(
    client: TestClient, db_session: Session
) -> None:
    token = prefill.make_token(ready_card(db_session).id)

    first = open_link(client, token)
    assert locked(first) and "placeholder='MM-DD-YYYY'" in first.text
    assert "To verify your identity, please enter your date of birth." in first.text
    assert "id='pick' type='date'" in first.text
    # The browser runs the page's one script only if its hash matches.
    script = first.text.split("<script>")[1].split("</script>")[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in first.headers["content-security-policy"]

    wrong = enter_dob(client, token, date(1985, 3, 15))
    assert locked(wrong) and "does not match" in wrong.text and not proof_from(wrong)

    right = enter_dob(client, token)
    assert " disabled" not in right.text.split("</style>")[1] and proof_from(right)
    assert "1985" not in right.text.split("</style>")[1]


@pytest.mark.parametrize("typed", ["03-14-1985", "03/14/1985", "3-14-1985", "03141985"])
def test_the_date_of_birth_is_read_month_first(
    client: TestClient, db_session: Session, typed: str
) -> None:
    token = prefill.make_token(ready_card(db_session).id)

    assert proof_from(post(client, token, dob=typed))


def test_a_badly_typed_date_asks_for_the_format_and_costs_no_try(
    client: TestClient, db_session: Session
) -> None:
    token = prefill.make_token(ready_card(db_session).id)

    for typed in ("14-03-1985", "1985-03-14", "3141985", "02-30-1985", "march", "03-14-85"):
        response = post(client, token, dob=typed)

        assert response.status_code == 200 and locked(response)
        assert "as MM-DD-YYYY" in response.text

    assert proof_from(enter_dob(client, token))


@pytest.mark.parametrize("consent", ["yes", "no"])
def test_an_answer_without_the_check_goes_nowhere(
    client: TestClient, db_session: Session, consent: str
) -> None:
    card = ready_card(db_session)
    other = ready_card(db_session)
    token = prefill.make_token(card.id)
    borrowed = proof_from(enter_dob(client, prefill.make_token(other.id)))
    assert borrowed

    for proof in ("", "made-up", token, borrowed):
        response = post(client, token, consent=consent, verified=proof)

        assert response.status_code == 200 and "location" not in response.headers
        assert locked(response)

    assert consents(db_session) == []


def test_too_many_wrong_dates_stop_that_link_but_not_a_new_one(
    client: TestClient, db_session: Session
) -> None:
    card = ready_card(db_session)
    token = prefill.make_token(card.id)
    proof = proof_from(enter_dob(client, token))

    for _ in range(prefill.DOB_ATTEMPTS - 1):
        assert "does not match" in enter_dob(client, token, date(1990, 1, 1)).text

    last = enter_dob(client, token, date(1990, 1, 1))
    assert last.status_code == 410 and "Too many" in last.text

    # Not even the right date, or an earlier proof, gets through now.
    for response in (
        open_link(client, token),
        enter_dob(client, token),
        post(client, token, consent="yes", verified=proof),
    ):
        assert response.status_code == 410 and "Too many" in response.text

    newer = prefill.make_token(card.id, now=datetime.now(UTC) + timedelta(seconds=5))
    assert answer(client, newer, "yes").status_code == 303


def test_a_referral_without_a_date_of_birth_cannot_be_sent_or_opened(
    client: TestClient, db_session: Session, staff: Any, twilio: FakeTwilio
) -> None:
    card = ready_card(db_session, dob=None)

    assert "date of birth" in draft(client, staff, card)["blocked_reason"]
    assert send(client, staff, card).status_code == 422 and twilio.calls == []
    assert open_link(client, prefill.make_token(card.id)).status_code == 410
