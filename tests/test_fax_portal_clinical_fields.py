from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from fax_portal_helpers import auth_headers, make_user
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.fax_portal import CCFpFax, CCFpFaxPatient, CCFpReferralBoard
from app.services import fax_portal_booking
from app.services.comprehend_parser import parse_payload, to_email
from app.services.fax_portal_ingest import process_payload, store_payload

FIXTURE = Path(__file__).parent / "fixtures" / "comprehend_sample.json"

# The shape Comprehend sends (made-up address).
NEW_FIELDS = {
    "Diagnosis": "Elevated liver enzymes",
    "DiagnosticStudies": "Ultrasound Fibroscan/Elastography of the liver - 91200 or 76981",
    "ICDCodes": ["R74.8"],
    "UltrasoundExamType": "Ultrasound Fibroscan/Elastography of the liver",
    "PatientEmail": "pat.sample@example.com",
}


def payload(**overrides: Any) -> dict[str, Any]:
    return {**json.loads(FIXTURE.read_text(encoding="utf-8")), **overrides}


def ingest(db: Session, **overrides: Any) -> list[CCFpReferralBoard]:
    body = json.dumps(payload(**overrides)).encode()
    result = process_payload(db, store_payload(db, body).id)
    assert result.parse_error is None

    return [db.get(CCFpReferralBoard, i) for i in result.referral_ids]


def test_the_new_fields_are_stored_on_the_fax_the_patient_and_the_card(
    db_session: Session,
) -> None:
    [card] = ingest(db_session, **NEW_FIELDS)

    assert card.email == "pat.sample@example.com"
    assert card.diagnosis == "Elevated liver enzymes"
    assert card.diagnostic_studies == NEW_FIELDS["DiagnosticStudies"]
    assert card.icd_codes == ["R74.8"]
    assert card.ultrasound_exam_type == NEW_FIELDS["UltrasoundExamType"]
    fax = db_session.get(CCFpFax, card.fax_id)
    assert fax.diagnoses_raw == "Elevated liver enzymes" and fax.icd_codes == ["R74.8"]
    assert fax.ultrasound_exam_type == NEW_FIELDS["UltrasoundExamType"]
    patient = db_session.scalars(
        select(CCFpFaxPatient).where(CCFpFaxPatient.fax_id == fax.id)
    ).one()
    assert patient.email == "pat.sample@example.com"


def test_a_fax_without_the_new_fields_still_comes_in(db_session: Session) -> None:
    [card] = ingest(db_session, Diagnoses="Old style diagnosis")

    assert card.email is None and card.icd_codes is None
    assert card.ultrasound_exam_type is None
    assert card.diagnosis == "Old style diagnosis"


@pytest.mark.parametrize(
    "value", ["", "N/A", "not on file", "a@b", "a@b.com, c@d.com", "x" * 150 + "@example.com"]
)
def test_a_doubtful_email_is_left_blank(value: str) -> None:
    assert to_email(value) is None


def test_with_two_patients_a_single_value_goes_to_neither() -> None:
    two = payload(**NEW_FIELDS, **{"PHI Name": ["Ann One", "Bob Two"]})

    parsed = parse_payload(two)

    for details in parsed.details:
        assert all(value is None for value in details.values())
    # Still kept as what the fax said.
    assert parsed.fax["icd_codes"] == ["R74.8"]


def test_with_two_patients_a_list_per_patient_is_split() -> None:
    two = payload(
        **{
            "PHI Name": ["Ann One", "Bob Two"],
            "PatientEmail": ["ann@example.com", "bob@example.com"],
            "Diagnosis": ["First", "Second"],
            "ICDCodes": [["R74.8"], ["K76.0"]],
        }
    )

    first, second = parse_payload(two).details

    assert (first["email"], first["diagnosis"], first["icd_codes"]) == (
        "ann@example.com",
        "First",
        ["R74.8"],
    )
    assert (second["email"], second["icd_codes"]) == ("bob@example.com", ["K76.0"])


def test_staff_see_and_correct_them_in_review(client: TestClient, db_session: Session) -> None:
    [card] = ingest(db_session, **NEW_FIELDS)
    staff = make_user(db_session, "sales")
    headers = auth_headers(client, staff)
    url = f"/fax-portal/referrals/{card.id}/intake"

    fields = client.get(url, headers=headers).json()["fields"]
    assert fields["email"] == "pat.sample@example.com" and fields["icd_codes"] == ["R74.8"]

    response = client.patch(
        url,
        json={
            "row_version": card.row_version,
            "diagnosis": "Fatty liver",
            "icd_codes": ["K76.0", " R74.8 ", "K76.0", ""],
            "ultrasound_exam_type": None,
        },
        headers=headers,
    )

    assert response.status_code == 200, response.text
    case = client.get(f"/fax-portal/referrals/{card.id}/case", headers=headers).json()
    assert case["fields"]["diagnosis"] == "Fatty liver"
    assert case["fields"]["icd_codes"] == ["K76.0", "R74.8"]
    assert case["fields"]["ultrasound_exam_type"] is None
    assert case["fields"]["diagnostic_studies"] == NEW_FIELDS["DiagnosticStudies"]


def test_the_email_from_the_fax_prefills_the_booking_form(db_session: Session) -> None:
    [card] = ingest(db_session, **NEW_FIELDS)

    url = fax_portal_booking.prefill_booking_url("https://acuity.test/s?owner=1", card)

    assert parse_qs(urlsplit(url).query)["email"] == ["pat.sample@example.com"]
    # Clinical details never go into the link.
    assert "R74.8" not in url and "liver" not in url.lower()
