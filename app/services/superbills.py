from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from html import escape, unescape
from zoneinfo import ZoneInfo

from email_validator import EmailNotValidError, validate_email
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.time_utils import FALLBACK_TIMEZONE
from app.integrations.gmail_client import GmailApiError, send_email
from app.integrations.westfax_client import FaxAttachment
from app.models.auth import CCUser
from app.models.production import (
    Appointment,
    AppointmentPaymentInfo,
    Clinic,
    ClinicalStaff,
)
from app.repositories.patients import (
    get_appointment_by_appointment_id,
    get_clinic,
    get_patient_intake,
)
from app.repositories.superbills import (
    get_cpt_codes_for_appointment_type,
    get_payment_info,
    list_active_clinical_staff,
)
from app.schemas.superbills import (
    ITEMIZED_RECEIPT_EXCLUDED_FIELDS,
    DocumentType,
    Icd10OptionResponse,
    Icd10OptionsResponse,
    SuperbillForm,
    SuperbillPrefillResponse,
    SuperbillSendResponse,
    SuperbillStaffOption,
)
from app.services.dashboard import build_patient_name
from app.services.superbill_icd10 import clean_text, suggest_icd10
from app.services.superbill_icd10_options import find_icd10_options
from app.services.superbill_pdf import (
    COMPANY_PHONE,
    LEGAL_NAME,
    WEBSITE,
    SuperbillPdfData,
    render_superbill_pdf,
)

logger = logging.getLogger(__name__)

SONOGRAPHER_ROLES = frozenset({"sonographer"})
INTERPRETING_ROLES = frozenset({"radiologist", "cardiologist"})

# payment_mode (lower-cased) -> printed payment method. Anything else (Split,
# Other, None, No Charge, Unpaid, ...) is left blank for staff to fill in.
# "Paid (No Record)" is how cash payments are usually recorded.
PAYMENT_METHODS = {
    "card": "CREDIT CARD",
    "cash": "CASH",
    "paid (no record)": "CASH",
}


DOCUMENT_LABELS: dict[str, str] = {
    "superbill": "superbill",
    "itemized_receipt": "itemized receipt",
}


def build_invoice_number(appointment_id: str) -> str:
    """Never repeats: appointment_id is unique, so one appointment has one
    superbill number however often it is regenerated or resent."""
    return f"SB-{appointment_id}"


def _get_appointment_or_404(prod_db: Session, appointment_id: str) -> Appointment:
    appointment = get_appointment_by_appointment_id(prod_db, appointment_id)

    if appointment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        )

    return appointment


def _clinic_timezone(clinic: Clinic | None) -> ZoneInfo:
    try:
        return ZoneInfo((clinic.timezone if clinic else None) or FALLBACK_TIMEZONE)
    except (KeyError, ValueError):
        return ZoneInfo(FALLBACK_TIMEZONE)


def _local_date(value: datetime, tz: ZoneInfo) -> date:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)

    return value.astimezone(tz).date()


def format_phone(raw: str | None) -> str:
    """+12244763496 -> (224) 476-3496. Anything that is not a 10-digit US
    number (after dropping a leading 1) is returned unchanged."""
    if not raw:
        return ""

    digits = re.sub(r"\D", "", raw)

    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]

    if len(digits) != 10:
        return raw.strip()

    return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"


def format_dob(raw: str | None) -> str:
    """patients.dob is free text, usually MM/DD/YYYY. Known formats are
    normalized to MM/DD/YYYY; anything else is passed through for staff to fix."""
    value = (raw or "").strip()

    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(value, fmt).strftime("%m/%d/%Y")
        except ValueError:
            continue

    return value


# patients.physician_name is free text typed by the patient. These values mean
# "no doctor" and are never used as a PCP name. Compared after _normalize_words.
_PCP_PLACEHOLDERS = frozenset(
    {
        "none",
        "na",
        "n a",
        "nil",
        "null",
        "no",
        "unknown",
        "not applicable",
        "self",
        "myself",
        "my self",
        "me",
        "no doctor",
        "no pcp",
        "dont have",
        "do not have",
    }
)
_PCP_TEST_WORD = re.compile(r"\btest(?:er|ing)?\b", re.IGNORECASE)
_PCP_NPI_SUFFIX = re.compile(r"\bNPI\b.*$", re.IGNORECASE)
_PCP_PARENTHESES = re.compile(r"\([^)]*\)?")
_PCP_NAME_MAX = 120  # SuperbillForm.pcp_name max_length


def _normalize_words(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.lower()).split())


def clean_pcp_name(raw: str | None, *, patient_name: str = "") -> str:
    """A usable PCP name from patients.physician_name, or "" when it is blank or
    junk: placeholders (None, N/A, my self, ...), test values, mostly-digit
    values (a phone typed in the wrong field), or the patient's own name.
    HTML entities are decoded and anything after "NPI" or in parentheses
    (numbers, notes) is dropped."""
    value = unescape(raw or "")
    value = _PCP_NPI_SUFFIX.sub("", value)
    value = _PCP_PARENTHESES.sub("", value)
    value = " ".join(value.split()).strip(" ,;:-/")

    letters = sum(ch.isalpha() for ch in value)
    digits = sum(ch.isdigit() for ch in value)

    if letters < 2 or digits >= letters:
        return ""

    normalized = _normalize_words(value)

    if normalized in _PCP_PLACEHOLDERS or _PCP_TEST_WORD.search(value):
        return ""

    if patient_name and normalized == _normalize_words(patient_name):
        return ""

    return value[:_PCP_NAME_MAX].rstrip(" ,;:-/")


def _staff_display_name(staff: ClinicalStaff) -> str:
    name = f"{staff.first_name} {staff.last_name}".strip()
    return f"{name}, {staff.credentials}" if staff.credentials else name


def _staff_options(staff: list[ClinicalStaff], roles: frozenset[str]) -> list[SuperbillStaffOption]:
    return [
        SuperbillStaffOption(
            id=member.id,
            role=member.role,
            display_name=_staff_display_name(member),
            npi=member.npi,
        )
        for member in staff
        if member.role in roles
    ]


def _service_location(clinic: Clinic | None) -> str:
    address = (clinic.address or "").strip() if clinic else ""
    return f"{LEGAL_NAME} – {address}" if address else LEGAL_NAME


def _date_of_service(appointment: Appointment, tz: ZoneInfo) -> date | None:
    if appointment.appointment_datetime is not None:
        return _local_date(appointment.appointment_datetime, tz)

    if appointment.date is not None:
        return (
            appointment.date.date() if isinstance(appointment.date, datetime) else appointment.date
        )

    return None


def _payment_prefill(
    payment: AppointmentPaymentInfo | None,
    appointment: Appointment,
    *,
    date_of_service: date,
    tz: ZoneInfo,
    warnings: list[str],
    label: str,
) -> tuple[Decimal, str, date]:
    """Total (also used as Amount Paid), payment method and date paid.

    One rule for now: Total = Amount Paid = final_price. Nothing is blocked;
    anything unusual becomes a warning and staff edit the values. label names
    the document in warnings ("superbill", "itemized receipt").
    """
    fallback_price = Decimal(str(appointment.price)) if appointment.price is not None else None

    if payment is None:
        warnings.append(
            "No payment record was found for this appointment. The amount is taken "
            "from the appointment price; verify the amount, payment method and date paid."
        )
        return fallback_price or Decimal("0.00"), "", date_of_service

    mode = (payment.payment_mode or "").strip()

    total = payment.final_price if payment.final_price is not None else fallback_price
    if total is None:
        total = Decimal("0.00")
        warnings.append("No price was found for this appointment. Enter the amount.")

    if mode.lower() == "unpaid":
        warnings.append(
            f"This appointment is marked as unpaid. Verify the payment before sending {_a(label)}."
        )
    elif total == 0:
        warnings.append(
            f"This appointment had no charge ($0.00, payment mode: {mode or 'blank'}). "
            f"Verify the amount before sending {_a(label)}."
        )

    method = PAYMENT_METHODS.get(mode.lower(), "")
    if not method:
        warnings.append(
            f"The payment method could not be determined (payment mode: {mode or 'blank'}). "
            "Enter it manually."
        )

    if payment.paid_at is not None:
        date_paid = _local_date(payment.paid_at, tz)
    else:
        date_paid = date_of_service
        warnings.append(
            "No payment date is recorded; the date paid defaults to the date of service."
        )

    return total, method, date_paid


def _a(label: str) -> str:
    return f"an {label}" if label[:1] in "aeiou" else f"a {label}"


def _receipt_diagnosis_warning(description: str, reason: str | None) -> str:
    chosen = clean_text(reason)
    if description:
        return (
            f"The diagnosis description is suggested from the patient's reason for the exam "
            f'("{chosen}"). Confirm it.'
        )
    return "No diagnosis description could be suggested. Enter it if needed."


def get_superbill_prefill(
    prod_db: Session,
    *,
    appointment_id: str,
    document_type: DocumentType = "superbill",
) -> SuperbillPrefillResponse:
    """Suggested values for either document. For an itemized receipt the
    fields it leaves out are blank and get no warnings."""
    receipt = document_type == "itemized_receipt"
    label = DOCUMENT_LABELS[document_type]
    appointment = _get_appointment_or_404(prod_db, appointment_id)
    clinic = get_clinic(prod_db, appointment.clinic_id) if appointment.clinic_id else None
    intake = get_patient_intake(prod_db, appointment_id)
    tz = _clinic_timezone(clinic)

    warnings: list[str] = []

    date_of_service = _date_of_service(appointment, tz)
    if date_of_service is None:
        date_of_service = datetime.now(tz).date()
        warnings.append("The appointment has no date; enter the date of service.")

    exam_name = (appointment.appointment_type or "").strip()
    cpt_codes: list[str] | None = None

    if exam_name:
        cpt_codes = get_cpt_codes_for_appointment_type(prod_db, appointment.appointment_type or "")
    elif receipt:
        warnings.append("The appointment has no exam type; enter the exam description.")
    else:
        warnings.append("The appointment has no exam type; enter the CPT codes and description.")

    if exam_name and not cpt_codes and not receipt:
        warnings.append(f'No CPT code is set up for "{exam_name}". Enter the CPT codes manually.')

    payment = get_payment_info(prod_db, appointment_id)
    total, method, date_paid = _payment_prefill(
        payment,
        appointment,
        date_of_service=date_of_service,
        tz=tz,
        warnings=warnings,
        label=label,
    )

    if not (appointment.email or "").strip():
        warnings.append("The appointment has no email address. Enter the patient's email to send.")

    if not receipt and (intake is None or not (intake.dob or "").strip()):
        warnings.append("No date of birth is on file. Enter it before sending.")

    patient_name = build_patient_name(appointment)

    # Only the name: intake has no practice, NPI or phone for the doctor, and
    # the fax-portal provider data cannot yet be linked to an appointment.
    pcp_name = clean_pcp_name(intake.physician_name if intake else None, patient_name=patient_name)
    # The itemized receipt has no primary care provider, so no PCP warning.
    if not receipt and pcp_name:
        warnings.append(
            "The primary care provider name is taken from the patient's intake form. "
            "Confirm it is their PCP; use Search NPI Registry to fill the NPI and phone."
        )
    elif not receipt:
        warnings.append(
            "No primary care provider is on file. Enter the PCP name and use "
            "Search NPI Registry to fill the NPI and phone, or enter them manually."
        )

    icd10 = suggest_icd10(
        appointment.appointment_type,
        intake.reason if intake else None,
        intake.reason_other if intake else None,
    )
    if receipt:
        warnings.append(
            _receipt_diagnosis_warning(icd10.description, intake.reason if intake else None)
        )
    else:
        warnings.append(icd10.warning)

    staff = list_active_clinical_staff(prod_db)

    form = SuperbillForm(
        patient_name=patient_name,
        date_of_birth=format_dob(intake.dob if intake else None),
        phone=format_phone(appointment.phone),
        email=(appointment.email or "").strip(),
        date_of_service=date_of_service,
        service_location=_service_location(clinic),
        pcp_name=pcp_name,
        cpt_codes=", ".join(cpt_codes or []),
        modifier="-",
        description=exam_name,
        icd10_codes=icd10.codes,
        diagnosis_description=icd10.description,
        total=total,
        amount_paid=total,
        payment_method=method,
        date_paid=date_paid,
    )
    if receipt:
        form = _for_receipt(form)

    return SuperbillPrefillResponse(
        appointment_id=appointment.appointment_id,
        document_type=document_type,
        invoice_number=build_invoice_number(appointment.appointment_id),
        payment_mode=payment.payment_mode if payment else None,
        form=form,
        warnings=warnings,
        sonographers=_staff_options(staff, SONOGRAPHER_ROLES),
        interpreting_physicians=_staff_options(staff, INTERPRETING_ROLES),
    )


def get_superbill_icd10_options(prod_db: Session, *, appointment_id: str) -> Icd10OptionsResponse:
    appointment = _get_appointment_or_404(prod_db, appointment_id)
    intake = get_patient_intake(prod_db, appointment_id)
    reason = intake.reason if intake else None
    reason_other = intake.reason_other if intake else None
    found = find_icd10_options(appointment.appointment_type, reason, reason_other)

    return Icd10OptionsResponse(
        exam_type=clean_text(appointment.appointment_type),
        reason=clean_text(reason),
        reason_other=clean_text(reason_other),
        options=[
            Icd10OptionResponse(
                code=option.code, description=option.description, suggested=option.suggested
            )
            for option in found.options
        ],
        message=found.message,
    )


def _for_receipt(form: SuperbillForm) -> SuperbillForm:
    """The form as an itemized receipt: the fields it leaves out are blanked,
    so they are never printed whatever the client sent."""
    return form.model_copy(
        update={
            "document_type": "itemized_receipt",
            **{field: "" for field in ITEMIZED_RECEIPT_EXCLUDED_FIELDS},
        }
    )


def _pdf_data(invoice_number: str, form: SuperbillForm) -> SuperbillPdfData:
    if form.document_type == "itemized_receipt":
        form = _for_receipt(form)

    return SuperbillPdfData(
        document_type=form.document_type,
        invoice_number=invoice_number,
        patient_name=form.patient_name,
        date_of_birth=form.date_of_birth,
        phone=form.phone,
        date_of_service=form.date_of_service,
        service_location=form.service_location,
        pcp_name=form.pcp_name,
        pcp_practice=form.pcp_practice,
        pcp_npi=form.pcp_npi,
        pcp_phone=form.pcp_phone,
        exam_performed_by=form.exam_performed_by,
        interpreting_physician=form.interpreting_physician,
        interpreting_physician_npi=form.interpreting_physician_npi,
        cpt_codes=form.cpt_codes,
        modifier=form.modifier,
        description=form.description,
        icd10_codes=form.icd10_codes,
        diagnosis_description=form.diagnosis_description,
        total=form.total,
        amount_paid=form.amount_paid,
        payment_method=form.payment_method,
        date_paid=form.date_paid,
    )


def superbill_filename(invoice_number: str, document_type: DocumentType = "superbill") -> str:
    if document_type == "itemized_receipt":
        return f"ScanX-Itemized-Receipt-{invoice_number}.pdf"
    return f"ScanX-Superbill-{invoice_number}.pdf"


def render_superbill_preview(
    prod_db: Session,
    *,
    appointment_id: str,
    form: SuperbillForm,
) -> tuple[str, bytes]:
    """Returns (filename, pdf bytes). Nothing is stored."""
    appointment = _get_appointment_or_404(prod_db, appointment_id)
    invoice_number = build_invoice_number(appointment.appointment_id)

    return (
        superbill_filename(invoice_number, form.document_type),
        render_superbill_pdf(_pdf_data(invoice_number, form)),
    )


def _validated_recipient(raw_email: str, label: str) -> str:
    candidate = raw_email.strip()

    if not candidate:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Enter the patient's email address to send the {label}.",
        )

    try:
        return validate_email(candidate, check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"The email address is not valid: {exc}",
        ) from exc


def _greeting_name(patient_name: str) -> str:
    parts = patient_name.split()
    return parts[0] if parts else "there"


def build_email_subject(invoice_number: str, document_type: DocumentType = "superbill") -> str:
    title = "Itemized Receipt" if document_type == "itemized_receipt" else "Superbill"
    return f"Your ScanX Health {title} – Invoice {invoice_number}"


def build_email_body(
    *, first_name: str, date_of_service: date, document_type: DocumentType = "superbill"
) -> str:
    service_day = f"{date_of_service:%B} {date_of_service.day}, {date_of_service.year}"
    document = DOCUMENT_LABELS[document_type]

    paragraphs = [
        f"Hi {escape(first_name)},",
        f"Thank you for choosing ScanX Health. Attached is your {document} (paid invoice) "
        f"for your exam on {escape(service_day)}.",
        "ScanX Health LLC is an out-of-network provider and has not submitted a claim on "
        "your behalf.",
        f"If any detail on the {document} looks incorrect, just reply to this email or call "
        f"us at {COMPANY_PHONE} and we'll send a corrected copy.",
        f"Thank you,<br>{LEGAL_NAME}<br>{COMPANY_PHONE} &middot; {WEBSITE}",
    ]

    return "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)


def send_superbill(
    prod_db: Session,
    *,
    appointment_id: str,
    form: SuperbillForm,
    actor: CCUser,
) -> SuperbillSendResponse:
    """Rebuilds the PDF from the submitted values (the same values give the
    same PDF staff previewed) and emails it. No payment check here and
    nothing is stored yet; the sent email in the Gmail mailbox is the record.
    """
    appointment = _get_appointment_or_404(prod_db, appointment_id)
    document_type = form.document_type
    recipient = _validated_recipient(form.email, DOCUMENT_LABELS[document_type])
    invoice_number = build_invoice_number(appointment.appointment_id)

    pdf = render_superbill_pdf(_pdf_data(invoice_number, form))

    try:
        gmail_message_id = send_email(
            to=[recipient],
            cc=[],
            bcc=[],
            subject=build_email_subject(invoice_number, document_type),
            html_body=build_email_body(
                first_name=_greeting_name(form.patient_name),
                date_of_service=form.date_of_service,
                document_type=document_type,
            ),
            attachments=[
                FaxAttachment(
                    filename=superbill_filename(invoice_number, document_type),
                    content=pdf,
                    content_type="application/pdf",
                )
            ],
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except GmailApiError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gmail could not accept the email: {exc.message}",
        ) from exc

    logger.info(
        "%s %s sent (appointment_id=%s, user_id=%s, gmail_message_id=%s)",
        DOCUMENT_LABELS[document_type].capitalize(),
        invoice_number,
        appointment_id,
        actor.id,
        gmail_message_id,
    )

    return SuperbillSendResponse(
        document_type=document_type,
        invoice_number=invoice_number,
        to_address=recipient,
        gmail_message_id=gmail_message_id,
        sent_at=datetime.now(UTC),
    )
