from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.services import patients


def appointment(exam: str | None, category: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        appointment_id="1818503125",
        first_name="Loreto",
        last_name="Treviño",
        appointment_type=exam,
        category=category,
        appointment_datetime=datetime(2026, 12, 22, 10, 30),
        clinic_id=2,
        price=None,
        amount_paid=None,
        paid=True,
    )


@pytest.fixture(autouse=True)
def fixed_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(patients, "derive_status_and_tone", lambda appt: ("Scheduled", "blue"))
    monkeypatch.setattr(patients, "build_local_time", lambda appt, tz: "10:30")


def visit(exam: str | None, category: str | None = None):
    return patients._build_visit_summary(
        appointment(exam, category),  # type: ignore[arg-type]
        clinic_names={2: "ScanX Fairview"},
        clinic_timezones={},
    )


def test_a_fibroscan_visit_has_a_report_file_name() -> None:
    # Same value the check-in message shows: FIRSTNAME_LASTNAME_APPOINTMENTID.
    assert visit("FibroScan / Liver Elastography").report_file_name == "LORETO_TREVIÑO_1818503125"


def test_other_exams_have_no_report_file_name() -> None:
    assert visit("Thyroid Ultrasound").report_file_name is None
    assert visit(None, "Abdominal").report_file_name is None
