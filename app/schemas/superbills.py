from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

# Free-text fields are capped so one oversized value cannot push the PDF
# layout off the page.
_SHORT = 120
_MEDIUM = 200

# "superbill": for patients with a doctor or a doctor's order.
# "itemized_receipt": for patients without one; a shorter document that leaves
# out the billing fields (see ITEMIZED_RECEIPT_EXCLUDED_FIELDS).
DocumentType = Literal["superbill", "itemized_receipt"]

# Form fields that are never printed on an itemized receipt, even when sent.
ITEMIZED_RECEIPT_EXCLUDED_FIELDS = (
    "date_of_birth",
    "pcp_name",
    "pcp_practice",
    "pcp_npi",
    "pcp_phone",
    "interpreting_physician_npi",
    "cpt_codes",
    "modifier",
    "icd10_codes",
)


class SuperbillForm(BaseModel):
    """Every value printed on the superbill or itemized receipt. All of it is
    editable by staff; the prefill endpoint only suggests values. The invoice
    number is not here because it is not editable: the server always derives
    it from the appointment id.
    """

    document_type: DocumentType = "superbill"

    # Patient
    patient_name: str = Field(min_length=1, max_length=_SHORT)
    date_of_birth: str = Field(default="", max_length=30)
    phone: str = Field(default="", max_length=30)
    email: str = Field(default="", max_length=254)
    date_of_service: date

    service_location: str = Field(default="", max_length=_MEDIUM)

    # Primary care provider (name from intake; NPI/phone via NPI Registry search)
    pcp_name: str = Field(default="", max_length=_SHORT)
    pcp_practice: str = Field(default="", max_length=_SHORT)
    pcp_npi: str = Field(default="", max_length=20)
    pcp_phone: str = Field(default="", max_length=30)

    # ScanX staff
    exam_performed_by: str = Field(default="", max_length=_SHORT)
    interpreting_physician: str = Field(default="", max_length=_SHORT)
    interpreting_physician_npi: str = Field(default="", max_length=20)

    # Service line (one combined line). ICD-10 codes and diagnosis description
    # are suggested from the intake reason (app/services/superbill_icd10.py).
    cpt_codes: str = Field(default="", max_length=60)
    modifier: str = Field(default="-", max_length=20)
    description: str = Field(default="", max_length=_SHORT)
    icd10_codes: str = Field(default="", max_length=60)
    diagnosis_description: str = Field(default="", max_length=_MEDIUM)

    # Payment. Balance due is not a field: it is always total - amount_paid.
    total: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    amount_paid: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    payment_method: str = Field(default="", max_length=40)
    date_paid: date | None = None


class SuperbillStaffOption(BaseModel):
    id: int
    role: str
    display_name: str
    npi: str | None


class SuperbillPrefillResponse(BaseModel):
    """Suggested values for the Send Superbill / Send Itemized Receipt form.

    warnings: things staff should check before generating (unpaid, $0, no
    payment record, no CPT mapping, unknown payment method, ...). None of them
    blocks sending. For an itemized receipt, warnings about fields it leaves
    out are not given and those fields are blank.
    """

    appointment_id: str
    document_type: DocumentType
    invoice_number: str
    payment_mode: str | None
    form: SuperbillForm
    warnings: list[str]
    sonographers: list[SuperbillStaffOption]
    interpreting_physicians: list[SuperbillStaffOption]


class PcpSearchResult(BaseModel):
    """One NPI Registry match. Selecting it fills pcp_name (display_name),
    pcp_npi and pcp_phone; pcp_practice stays manual."""

    npi: str
    kind: str  # "individual" | "organization"
    display_name: str  # e.g. "Derek Lin, M.D." — the name to put in pcp_name
    credential: str | None
    specialty: str | None  # primary taxonomy, e.g. "Family Medicine"
    phone: str | None  # practice-location phone, formatted "(972) 943-8440"
    address: str | None  # practice location, e.g. "3032 Communications Pkwy, Plano, TX 75093"


class PcpSearchResponse(BaseModel):
    """
    searched: a plain-English summary of what was sent to the registry, for
      "No results for ..." messages.
    truncated: more matches exist than were returned; ask for a fuller name
      or a city.
    message: a hint to show above the results (none, too many, ...), or null.
    """

    searched: str
    results: list[PcpSearchResult]
    truncated: bool
    message: str | None


class Icd10OptionResponse(BaseModel):
    code: str  # "R14.0"
    description: str  # "Abdominal distension (gaseous)"
    suggested: bool  # fits the patient's reason; these come first


class Icd10OptionsResponse(BaseModel):
    """The exam's short list of ICD-10 codes. Codes outside it are allowed.

    reason / reason_other: what the patient chose and typed, to show above
      the list. message: a hint to show above the list, or null.
    """

    exam_type: str
    reason: str
    reason_other: str
    options: list[Icd10OptionResponse]
    message: str | None


class SuperbillSendResponse(BaseModel):
    document_type: DocumentType
    invoice_number: str
    to_address: str
    gmail_message_id: str
    sent_at: datetime
