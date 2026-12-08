from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.production import AppointmentPaymentInfo, ClinicalStaff, ExamCptCode


def get_payment_info(
    prod_db: Session,
    appointment_id: str,
) -> AppointmentPaymentInfo | None:
    return prod_db.scalar(
        select(AppointmentPaymentInfo).where(
            AppointmentPaymentInfo.appointment_id == appointment_id
        )
    )


def get_cpt_codes_for_appointment_type(
    prod_db: Session,
    appointment_type: str,
) -> list[str] | None:
    """The CPT codes set up for an Acuity appointment type, or None when the
    type has no active row. The match ignores case and surrounding spaces,
    like the table's unique index, but keeps inner spaces as Acuity has them.
    """
    row = prod_db.scalar(
        select(ExamCptCode).where(
            func.lower(func.btrim(ExamCptCode.appointment_type))
            == appointment_type.strip().lower(),
            ExamCptCode.active.is_(True),
        )
    )

    return list(row.cpt_codes) if row is not None else None


def list_active_clinical_staff(prod_db: Session) -> list[ClinicalStaff]:
    return list(
        prod_db.scalars(
            select(ClinicalStaff)
            .where(ClinicalStaff.active.is_(True))
            .order_by(ClinicalStaff.last_name, ClinicalStaff.first_name)
        )
    )
