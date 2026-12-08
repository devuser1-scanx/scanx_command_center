from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

import jwt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.integrations import signed_urls
from app.models.auth import CCUser
from app.models.fax_portal import (
    CCFpActivityLog,
    CCFpReferralBoard,
    CCFpReferralExam,
    CCFpStatus,
)
from app.schemas.fax_portal import (
    PrefillExamOption,
    PrefillLinkDraftResponse,
    SendMessageResponse,
)
from app.services import fax_portal_messages, inbox, inbox_catalog
from app.services.fax_portal_activity import log_activity
from app.services.fax_portal_booking import build_blank_booking_link, build_booking_link
from app.services.fax_portal_referrals import (
    REVIEW,
    InvalidMoveError,
    ReferralNotFoundError,
)

# "Send prefill link to patient": texts the patient a personal link, as the
# Inbox's exam RCS card (TWILIO_RCS_CARD_CONTENT_SID, same variables) with the
# personal link behind its button, or as a plain text when that is not set up.
# Opening it asks the patient whether we may use the referral's details to fill
# in the booking form. They can answer only after entering the date of birth on
# the referral; too many wrong dates and that link stops working.
# Yes: the Acuity page for their exam and clinic opens with
# their details (and the intake questions) filled in. No: the same page opens
# with nothing about them filled in.
#
# The message carries only an opaque signed token: no date of birth or reason
# ever sits in the SMS or in our logs. The Acuity URL that does carry the
# details is built only after the patient agrees, and goes to their browser over
# HTTPS only. The token expires, and it stops working once the referral is
# booked or closed. The link is never stored in the message log.
#
# Never log names, numbers, tokens or the Acuity URL: only ids.
logger = logging.getLogger(__name__)

R = CCFpReferralBoard

TOKEN_TYPE = "fp_prefill_booking"
TOKEN_DAYS = 7

# The public path the text points to (see routes/fax_portal_public.py).
LINK_PATH = "/fax-portal/book"

NOT_VALID = "This link is not valid. Please call us and we will help you book."
CANNOT_OPEN = "We could not open the booking page. Please call us and we will help."

# What stands where the link was in the message log: the link itself is a key to
# the patient's booking form, so it is not kept or shown to staff.
HIDDEN_LINK = "[personal link sent]"

# Wrong dates of birth allowed per link, and how long a right one stays good for.
DOB_ATTEMPTS = 5
VERIFIED_MINUTES = 30
VERIFIED_TYPE = "fp_prefill_dob_verified"
DOB_FAILED = "prefill_dob_failed"
TOO_MANY_TRIES = "Too many incorrect attempts. Please call us and we will help you book."


class LinkError(Exception):
    """The link cannot be used; `message` is safe to show to the patient."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotVerifiedError(Exception):
    """An answer without a current date of birth check behind it."""


def make_token(referral_id: int, *, now: datetime | None = None) -> str:
    issued = now or datetime.now(UTC)

    return jwt.encode(
        {"typ": TOKEN_TYPE, "r": referral_id, "exp": issued + timedelta(days=TOKEN_DAYS)},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )


def _read_link(token: str) -> tuple[int, int]:
    """The referral id a token was made for, and its expiry (which tells one
    link from another). Raises LinkError if it is not one of ours, was altered,
    or has expired."""
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise LinkError("This link has expired. Please call us and we will help you book.") from exc
    except jwt.PyJWTError as exc:
        raise LinkError(NOT_VALID) from exc

    referral_id = claims.get("r")

    if claims.get("typ") != TOKEN_TYPE or not isinstance(referral_id, int):
        raise LinkError(NOT_VALID)

    return referral_id, int(claims["exp"])


def read_token(token: str) -> int:
    return _read_link(token)[0]


def _secure_link(referral_id: int) -> str | None:
    base = (settings.public_api_base_url or "").rstrip("/")

    return f"{base}{LINK_PATH}/{make_token(referral_id)}" if base else None


def _exam_row(db: Session, card: R) -> CCFpReferralExam | None:
    return db.scalar(
        select(CCFpReferralExam).where(
            CCFpReferralExam.referral_id == card.id, CCFpReferralExam.slot == 1
        )
    )


def _exam_name(db: Session, card: R) -> str:
    row = _exam_row(db, card)

    return row.appointment_type.lower() if row and row.appointment_type else "ultrasound"


def _first_name(card: R) -> str:
    return (card.first_name or "").strip() or "there"


def _full_name(card: R) -> str:
    return " ".join(x for x in (card.first_name, card.last_name) if x) or "there"


def _suggested_title(card: R) -> str | None:
    gender = (card.gender or "").strip().lower()[:1]

    return {"f": "Ms.", "m": "Mr."}.get(gender)


def _card_exam(db: Session, card: R, chosen: str | None) -> inbox_catalog.Exam | None:
    """The Inbox exam (name and picture) for the card: the one the agent chose,
    else the one matching Exam 1 by its Acuity id, then by its name."""
    if chosen:
        return inbox_catalog.find_exam(chosen)

    row = _exam_row(db, card)

    if row is None:
        return None

    by_id = [
        exam
        for exam in inbox_catalog.EXAMS
        if exam.booking_link.endswith(f"={row.acuity_appointment_type_id}")
    ]

    if len(by_id) == 1:
        return by_id[0]

    # Some ids are shared (FibroScan and Liver): the name decides. The longest
    # match wins, so "Transabdominal" is not taken for "Abdominal".
    wanted = re.sub(r"[^a-z]", "", (row.appointment_type or "").lower())
    named = [exam for exam in (by_id or inbox_catalog.EXAMS) if exam.key in wanted]

    return max(named, key=lambda exam: len(exam.key)) if named else None


def _suggested_doctor(card: R) -> str:
    """The referring physician as the card shows it ("Dr. ..."); blank when the
    referral names none."""
    name = (card.physician_name or "").strip()

    if not name:
        return ""

    return name if re.match(r"dr(\.|\s)", name, re.IGNORECASE) else f"Dr. {name}"


def _content_sid(exam: inbox_catalog.Exam | None) -> str | None:
    """The Inbox's RCS card template for the exam (its own, else the default)."""
    if exam is None:
        return settings.twilio_rcs_card_content_sid

    return inbox.rcs_card_content_sid(exam.key)


def _choice_reason(title: str | None, exam: inbox_catalog.Exam | None, doctor: str) -> str | None:
    if title not in inbox_catalog.CARD_TITLES:
        return "Choose Mr. or Ms. for the card."

    if exam is None:
        return "Choose the exam for the card."

    if not doctor:
        return "Enter the ordering doctor's name for the card."

    return None


def _card_text(card: R, title: str | None, exam: inbox_catalog.Exam | None, doctor: str) -> str:
    """What the Inbox card says, as the agent sees it (the wording itself lives
    in the Twilio Content Template)."""
    name = exam.name if exam else "..."

    return (
        f"Book Your {name} Exam\n\n"
        f"Patient: {title or 'Mr./Ms.'} {_full_name(card)}\n"
        f"Examination Ordered: {name}\n"
        f"Ordering Doctor: {doctor or '...'}\n"
        "Examination Center: ScanX Health\n\n"
        "[Click here to book now]"
    )


def _message(db: Session, card: R, link: str) -> str:
    """The plain-text version, sent when there is no RCS card."""
    return (
        f"Hi {_first_name(card)}, this is ScanX Health about your {_exam_name(db, card)}. "
        f"Tap your personal link to choose a date and time: {link} The link is personal "
        f"to you and expires in {TOKEN_DAYS} days. Please don't share it."
    )


def _block_reason(db: Session, card: R) -> str | None:
    """Why the link cannot be sent now, or None."""
    status_row = db.get(CCFpStatus, card.status)

    if card.status == REVIEW:
        return "Release this referral from Intake Review before sending the link."

    if status_row is not None and not status_row.is_open:
        return "This referral is closed."

    if card.dob is None:
        return "Add the patient's date of birth before sending the link."

    if not settings.public_api_base_url:
        return "The public link address is not set up (PUBLIC_API_BASE_URL)."

    _, link_blocked = build_booking_link(db, card)

    if link_blocked:
        return link_blocked

    return fax_portal_messages.text_block_reason(db, card)


def build_draft(
    db: Session,
    referral_id: int,
    *,
    title: str | None = None,
    exam_key: str | None = None,
    doctor_name: str | None = None,
) -> PrefillLinkDraftResponse:
    """The message the patient will get (with a stand-in where the personal link
    goes), the choices the card needs, and why it cannot be sent yet, if so."""
    card = db.get(R, referral_id)

    if card is None:
        raise ReferralNotFoundError("Referral not found.")

    chosen_title = title or _suggested_title(card)
    exam = _card_exam(db, card, exam_key)
    # None: not touched, so the referral's physician; "": cleared by the agent.
    doctor = _suggested_doctor(card) if doctor_name is None else doctor_name.strip()
    as_card = bool(_content_sid(exam))
    reason = _block_reason(db, card)

    if reason is None and as_card:
        reason = _choice_reason(chosen_title, exam, doctor)

    return PrefillLinkDraftResponse(
        message=(
            _card_text(card, chosen_title, exam, doctor)
            if as_card
            else _message(db, card, "[personal link]")
        ),
        as_card=as_card,
        title=chosen_title,
        exam_key=exam.key if exam else None,
        doctor_name=doctor,
        title_options=list(inbox_catalog.CARD_TITLES),
        exam_options=[PrefillExamOption(key=e.key, name=e.name) for e in inbox_catalog.EXAMS],
        blocked_reason=reason,
    )


def send_prefill_link(
    db: Session,
    referral_id: int,
    *,
    user: CCUser,
    title: str | None = None,
    exam_key: str | None = None,
    doctor_name: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> SendMessageResponse:
    """Texts the patient their personal booking link (same rules and record as
    any text: opt-outs, do-not-call, sending hours, the message log). Commits."""
    card = db.get(R, referral_id)

    if card is None:
        raise ReferralNotFoundError("Referral not found.")

    reason = _block_reason(db, card)

    if reason is not None:
        raise InvalidMoveError(reason)

    link = _secure_link(card.id)

    if link is None:  # pragma: no cover - _block_reason already checked
        raise InvalidMoveError("The public link address is not set up (PUBLIC_API_BASE_URL).")

    exam = _card_exam(db, card, exam_key)
    content_sid = _content_sid(exam)
    variables: dict[str, str] | None = None
    logged = _message(db, card, HIDDEN_LINK)

    if content_sid:
        chosen_title = title or _suggested_title(card)
        doctor = _suggested_doctor(card) if doctor_name is None else doctor_name.strip()
        choice = _choice_reason(chosen_title, exam, doctor)

        if choice is not None or chosen_title is None or exam is None:
            raise InvalidMoveError(choice or "Choose the card details first.")

        try:
            image = signed_urls.get_signed_media_url(exam.image)
        except signed_urls.SignedUrlError as exc:
            raise fax_portal_messages.MessageSendError(
                "The exam picture for the card could not be loaded. Please try again."
            ) from exc

        # The same six values, in the same order, as the Inbox's RCS card.
        variables = {
            "1": chosen_title,
            "2": _full_name(card),
            "3": doctor,
            "4": image,
            "5": link,
            "6": exam.name,
        }
        logged = f"{_card_text(card, chosen_title, exam, doctor)} {HIDDEN_LINK}"

    result = fax_portal_messages.send_message(
        db,
        referral_id,
        _message(db, card, link),
        None,
        user=user,
        ip_address=ip_address,
        user_agent=user_agent,
        content_sid=content_sid,
        content_variables=variables,
        log_body=logged,
    )

    log_activity(
        db,
        section="referral_case",
        action="send_prefill_link",
        user_id=user.id,
        referral_id=referral_id,
        fax_id=card.fax_id,
        details={"message_id": result.message_id},
        ip_address=ip_address,
        user_agent=user_agent,
    )
    db.commit()

    return result


def _linked_card(db: Session, token: str) -> R:
    """The referral a link is for, if the link can still be used."""
    referral_id, link = _read_link(token)
    card = db.get(R, referral_id)

    if card is None:
        raise LinkError(NOT_VALID)

    status_row = db.get(CCFpStatus, card.status)

    if status_row is not None and not status_row.is_open:
        raise LinkError(
            "This request is already complete. If you still need an appointment, please call us."
        )

    # With no date of birth there is nothing to check the patient against.
    if card.dob is None:
        logger.warning("Prefill link for referral %s has no date of birth to check", card.id)

        raise LinkError(CANNOT_OPEN)

    if _wrong_tries(db, card.id, link) >= DOB_ATTEMPTS:
        raise LinkError(TOO_MANY_TRIES)

    return card


def _wrong_tries(db: Session, referral_id: int, link: int) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(CCFpActivityLog)
            .where(
                CCFpActivityLog.referral_id == referral_id,
                CCFpActivityLog.action == DOB_FAILED,
                CCFpActivityLog.details["link"].as_integer() == link,
            )
        )
        or 0
    )


# MM-DD-YYYY, with dashes or slashes, or the same eight digits run together.
_DOB_FORMS = (
    re.compile(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})"),
    re.compile(r"(\d{2})(\d{2})(\d{4})"),
)


def parse_dob(entered: str) -> date | None:
    """The date the patient typed as MM-DD-YYYY, or None if it is not one."""
    for form in _DOB_FORMS:
        found = form.fullmatch(entered.strip())

        if found:
            month, day, year = (int(part) for part in found.groups())

            try:
                return date(year, month, day)
            except ValueError:
                return None

    return None


def verify_dob(
    db: Session,
    token: str,
    entered: str,
    *,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> str | None:
    """A short-lived proof if `entered` (MM-DD-YYYY) is the referral's date of
    birth, else None. A wrong date is recorded (never the date itself); the last
    allowed one raises LinkError. Commits."""
    referral_id, link = _read_link(token)
    # One check at a time per referral, so parallel guesses cannot pass the limit.
    db.execute(select(R.id).where(R.id == referral_id).with_for_update())
    card = _linked_card(db, token)

    given = parse_dob(entered)

    if given is None:
        return None

    if given != card.dob:
        tries = _wrong_tries(db, card.id, link) + 1
        log_activity(
            db,
            section="referral_case",
            action=DOB_FAILED,
            referral_id=card.id,
            fax_id=card.fax_id,
            details={"link": link},
            ip_address=ip_address,
            user_agent=user_agent,
        )
        db.commit()

        if tries >= DOB_ATTEMPTS:
            raise LinkError(TOO_MANY_TRIES)

        return None

    return jwt.encode(
        {
            "typ": VERIFIED_TYPE,
            "r": card.id,
            "exp": datetime.now(UTC) + timedelta(minutes=VERIFIED_MINUTES),
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )


def _is_verified(proof: str, referral_id: int) -> bool:
    try:
        claims: dict[str, Any] = jwt.decode(
            proof,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp"]},
        )
    except jwt.PyJWTError:
        return False

    return claims.get("typ") == VERIFIED_TYPE and claims.get("r") == referral_id


def check_link(db: Session, token: str) -> None:
    """Before asking for consent: raises LinkError (message safe for the
    patient) if the link cannot lead anywhere. Nothing is sent or recorded."""
    card = _linked_card(db, token)
    url, blocked = build_blank_booking_link(db, card)

    if url is None:
        logger.warning("Prefill link for referral %s could not be built: %s", card.id, blocked)

        raise LinkError(CANNOT_OPEN)


def open_link(
    db: Session,
    token: str,
    *,
    consent: bool,
    proof: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> str:
    """The Acuity URL for the patient's answer: prefilled if they agreed, blank
    (exam and clinic only) if not. Records the answer. Raises NotVerifiedError
    unless `proof` is from verify_dob for this referral."""
    card = _linked_card(db, token)

    if not _is_verified(proof, card.id):
        raise NotVerifiedError

    if consent:
        url, blocked = build_booking_link(db, card, include_intake_fields=True)
    else:
        url, blocked = build_blank_booking_link(db, card)

    if url is None:
        logger.warning("Prefill link for referral %s could not be built: %s", card.id, blocked)

        raise LinkError(CANNOT_OPEN)

    log_activity(
        db,
        section="referral_case",
        action="prefill_consent_yes" if consent else "prefill_consent_no",
        referral_id=card.id,
        fax_id=card.fax_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    db.commit()

    return url
