from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle

logger = logging.getLogger(__name__)

"""
Renders the superbill PDF, laid out after the Canva template staff used to
fill by hand. Uses the PDF built-in Helvetica family (close to the template's
Montserrat), so no font files are bundled. Built-in fonts cover Latin-1 only;
other characters render as blanks.

The output is deterministic (invariant=1): the same input always gives the
same bytes, so the PDF that is emailed is exactly the one staff previewed.
"""

# Keep this file small (now 900 x 248 px, margins trimmed). Memory use follows
# pixel size, not file size: a 7339 px wide logo took ~400 MiB to process and
# crashed the 512 MiB Cloud Run container.
LOGO_PATH = Path(__file__).resolve().parents[2] / "assets" / "superbill" / "scanx-logo.png"

# Company constants (confirmed by ScanX).
LEGAL_NAME = "ScanX Health LLC"
TAX_ID = "39-4607483"
ORGANIZATION_NPI = "1679427546"
COMPANY_PHONE = "(469) 804-6999"
WEBSITE = "www.scanx.care"
TAGLINE = "Modern Imaging. Simple Pricing."

NOTICE_LINES = (
    "ScanX Health LLC is an out-of-network provider.",
    "No claim has been submitted by ScanX Health LLC.",
    "This document is provided to the patient for submission to their insurance "
    "company for potential reimbursement or deductible credit.",
    "Reimbursement or deductible credit is determined solely by the patient's "
    "health plan and is not guaranteed by ScanX Health LLC.",
)

BRAND_BROWN = colors.HexColor("#7F5539")
INK = colors.HexColor("#1F1F1F")
DARK_BAR = colors.HexColor("#2B2B2B")
LABEL_GRAY = colors.HexColor("#555555")
VALUE_GRAY = colors.HexColor("#6B6B6B")
RULE_GRAY = colors.HexColor("#9A9A9A")

FONT = "Helvetica"
FONT_BOLD = "Helvetica-Bold"

PAGE_WIDTH, PAGE_HEIGHT = A4
LEFT = 58.0
RIGHT = PAGE_WIDTH - 58.0
MID = 320.0
NOTICE_TOP = 132.0  # the notice block is pinned above the footer band


@dataclass(frozen=True)
class SuperbillPdfData:
    invoice_number: str

    patient_name: str
    date_of_birth: str
    phone: str
    date_of_service: date

    service_location: str

    pcp_name: str
    pcp_practice: str
    pcp_npi: str
    pcp_phone: str

    exam_performed_by: str
    interpreting_physician: str
    interpreting_physician_npi: str

    cpt_codes: str
    modifier: str
    description: str
    icd10_codes: str
    diagnosis_description: str

    total: Decimal
    amount_paid: Decimal
    payment_method: str
    date_paid: date | None

    # "superbill" or "itemized_receipt". The receipt leaves out the tax ID,
    # organization NPI, date of birth, primary care provider, interpreting
    # physician NPI, CPT codes, modifier and ICD-10 codes.
    document_type: str = "superbill"

    @property
    def is_receipt(self) -> bool:
        return self.document_type == "itemized_receipt"


def format_money(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def format_date(value: date | None) -> str:
    return value.strftime("%m/%d/%Y") if value else ""


@lru_cache(maxsize=1)
def _logo() -> ImageReader | None:
    """The logo, read once per process."""
    try:
        return ImageReader(io.BytesIO(LOGO_PATH.read_bytes()))
    except OSError:
        logger.exception("Superbill logo not found or unreadable at %s", LOGO_PATH)
        return None


def _style(
    name: str, *, font: str = FONT, size: float = 8.5, color=INK, leading=None
) -> ParagraphStyle:
    return ParagraphStyle(
        name,
        fontName=font,
        fontSize=size,
        leading=leading or size * 1.25,
        textColor=color,
    )


ROW_STYLE = _style("row", size=9, color=VALUE_GRAY, leading=12)
PATIENT_STYLE = _style("patient", size=9.5, color=INK, leading=11.5)
CELL_STYLE = _style("cell", size=8, color=INK, leading=10)
HEAD_STYLE = _style("head", font=FONT_BOLD, size=7.5, color=colors.white, leading=9)
LOCATION_STYLE = _style("location", font=FONT_BOLD, size=10, color=LABEL_GRAY, leading=13)
NOTICE_STYLE = _style("notice", size=7.5, color=INK, leading=9.5)


def _text(value: str) -> str:
    """Escapes user input for a Paragraph (which parses a small XML dialect)."""
    return escape(value.strip())


def _labelled(label: str, value: str) -> str:
    return f'<font name="{FONT_BOLD}" color="#555555">{escape(label)}</font> {_text(value)}'


def _draw_paragraph(
    canvas: Canvas, markup: str, style: ParagraphStyle, x: float, top: float, width: float
) -> float:
    """Draws a paragraph whose top edge is at `top`; returns its bottom edge."""
    paragraph = Paragraph(markup, style)
    _, height = paragraph.wrapOn(canvas, width, PAGE_HEIGHT)
    paragraph.drawOn(canvas, x, top - height)
    return top - height


def _rule(canvas: Canvas, y: float, *, color=RULE_GRAY, width: float = 0.6) -> None:
    canvas.setStrokeColor(color)
    canvas.setLineWidth(width)
    canvas.line(LEFT, y, RIGHT, y)


def _draw_header(canvas: Canvas, data: SuperbillPdfData) -> None:
    top = PAGE_HEIGHT

    canvas.setFillColor(DARK_BAR)
    canvas.rect(0, top - 14, PAGE_WIDTH, 14, stroke=0, fill=1)

    logo = _logo()
    logo_width = 92.0

    if logo is not None:
        pixel_width, pixel_height = logo.getSize()
        logo_height = logo_width * pixel_height / pixel_width
        canvas.drawImage(logo, LEFT + 4, top - 42 - logo_height, logo_width, logo_height, mask=None)
        tagline_y = top - 42 - logo_height - 9
    else:
        canvas.setFont(FONT_BOLD, 22)
        canvas.setFillColor(INK)
        canvas.drawString(LEFT + 4, top - 70, "ScanX")
        tagline_y = top - 80

    canvas.setFont(FONT_BOLD, 6.2)
    canvas.setFillColor(INK)
    canvas.drawCentredString(LEFT + 4 + logo_width / 2, tagline_y, TAGLINE)

    if data.is_receipt:
        title, subtitle = "ITEMIZED RECEIPT", "PAID INVOICE"
    else:
        title, subtitle = "SUPERBILL / PAID INVOICE", "FOR OUT-OF-NETWORK INSURANCE REIMBURSEMENT"

    canvas.setFont(FONT_BOLD, 15)
    canvas.setFillColor(BRAND_BROWN)
    canvas.drawRightString(RIGHT, top - 62, title)

    canvas.setFont(FONT, 7)
    canvas.setFillColor(LABEL_GRAY)
    canvas.drawRightString(RIGHT, top - 77, subtitle)

    canvas.setFont(FONT, 11.5)
    canvas.setFillColor(INK)
    canvas.drawRightString(RIGHT - 4, top - 102, f"Invoice#: {data.invoice_number}")

    canvas.setLineWidth(3)
    canvas.setStrokeColor(BRAND_BROWN)
    canvas.line(LEFT, top - 120, 238, top - 120)
    canvas.setStrokeColor(DARK_BAR)
    canvas.line(238, top - 120, RIGHT, top - 120)


def _draw_parties(canvas: Canvas, data: SuperbillPdfData) -> float:
    top = PAGE_HEIGHT - 135

    canvas.setFont(FONT_BOLD, 11)
    canvas.setFillColor(INK)
    canvas.drawString(LEFT, top - 11, "Provider Information")
    canvas.drawString(MID, top - 11, "Patient Information")

    provider_rows = [("Legal Name:", LEGAL_NAME)]
    if not data.is_receipt:
        provider_rows += [
            ("Tax ID (EIN):", TAX_ID),
            ("Billing / Organization NPI (Type 2):", ORGANIZATION_NPI),
        ]
    provider_rows += [("Phone:", COMPANY_PHONE), ("Website:", WEBSITE)]

    patient_rows = [("Patient Name", data.patient_name)]
    if not data.is_receipt:
        patient_rows.append(("Date of Birth", data.date_of_birth))
    patient_rows += [
        ("Phone Number", data.phone),
        ("Date of Service", format_date(data.date_of_service)),
    ]

    y = top - 22
    for label, value in provider_rows:
        y = (
            _draw_paragraph(canvas, _labelled(label, value), ROW_STYLE, LEFT, y, MID - LEFT - 12)
            - 4
        )
    left_bottom = y

    value_x = MID + 82
    y = top - 22
    for label, value in patient_rows:
        canvas.setFont(FONT_BOLD, 9)
        canvas.setFillColor(LABEL_GRAY)
        canvas.drawString(MID, y - 9, label)
        canvas.drawString(value_x - 8, y - 9, ":")
        bottom = _draw_paragraph(
            canvas,
            _text(value),
            PATIENT_STYLE,
            value_x,
            y + 1,
            RIGHT - value_x,
        )
        canvas.setStrokeColor(INK)
        canvas.setLineWidth(0.5)
        canvas.line(value_x, bottom - 1.5, RIGHT - 10, bottom - 1.5)
        y = bottom - 6.5
    right_bottom = y

    bottom = min(left_bottom, right_bottom) - 6
    _rule(canvas, bottom)
    return bottom


def _draw_location(canvas: Canvas, data: SuperbillPdfData, top: float) -> float:
    canvas.setFont(FONT_BOLD, 10.5)
    canvas.setFillColor(INK)
    canvas.drawString(LEFT, top - 20, "Service Location:")
    bottom = _draw_paragraph(
        canvas, _text(data.service_location), LOCATION_STYLE, LEFT, top - 26, RIGHT - LEFT
    )
    bottom -= 12
    _rule(canvas, bottom)
    return bottom


def _draw_receipt_care_team(canvas: Canvas, data: SuperbillPdfData, top: float) -> float:
    """The itemized receipt has no primary care provider: only who performed
    and read the exam, side by side."""
    right_x = MID - 20
    left_bottom = _draw_paragraph(
        canvas,
        _labelled("Exam Performed By:", data.exam_performed_by),
        ROW_STYLE,
        LEFT,
        top - 16,
        right_x - LEFT - 14,
    )
    right_bottom = _draw_paragraph(
        canvas,
        _labelled("Interpreting Physician:", data.interpreting_physician),
        ROW_STYLE,
        right_x,
        top - 16,
        RIGHT - right_x,
    )

    bottom = min(left_bottom, right_bottom) - 11
    _rule(canvas, bottom)
    return bottom


def _draw_care_team(canvas: Canvas, data: SuperbillPdfData, top: float) -> float:
    if data.is_receipt:
        return _draw_receipt_care_team(canvas, data, top)

    canvas.setFont(FONT_BOLD, 11)
    canvas.setFillColor(INK)
    canvas.drawString(LEFT, top - 22, "PRIMARY CARE PROVIDER")

    right_x = MID - 20
    column_width = right_x - LEFT - 14
    y = top - 34
    for label, value in (
        ("Provider Name:", data.pcp_name),
        ("Practice / Clinic:", data.pcp_practice),
        ("Individual NPI:", data.pcp_npi),
        ("Phone:", data.pcp_phone),
    ):
        y = _draw_paragraph(canvas, _labelled(label, value), ROW_STYLE, LEFT, y, column_width) - 5
    left_bottom = y

    y = top - 34
    for label, value in (
        ("Exam Performed By:", data.exam_performed_by),
        ("Interpreting Physician:", data.interpreting_physician),
        ("Individual NPI:", data.interpreting_physician_npi),
    ):
        y = (
            _draw_paragraph(canvas, _labelled(label, value), ROW_STYLE, right_x, y, RIGHT - right_x)
            - 5
        )
    right_bottom = y

    bottom = min(left_bottom, right_bottom) - 6
    _rule(canvas, bottom)
    return bottom


def _draw_service_table(canvas: Canvas, data: SuperbillPdfData, top: float) -> float:
    if data.is_receipt:
        headers = ["DESCRIPTION", "DIAGNOSIS DESCRIPTION", "SERVICE DATE", "CHARGE"]
        values = [
            data.description,
            data.diagnosis_description,
            format_date(data.date_of_service),
            format_money(data.total),
        ]
        widths = [164, 185, 66, 64]
    else:
        headers = [
            "CPT CODE",
            "MODIFIER",
            "DESCRIPTION",
            "ICD-10",
            "DIAGNOSIS DESCRIPTION",
            "SERVICE DATE",
            "CHARGE",
        ]
        values = [
            data.cpt_codes,
            data.modifier,
            data.description,
            data.icd10_codes,
            data.diagnosis_description,
            format_date(data.date_of_service),
            format_money(data.total),
        ]
        widths = [62, 52, 92, 56, 102, 62, 53]

    table = Table(
        [
            [Paragraph(escape(header), HEAD_STYLE) for header in headers],
            [Paragraph(_text(value), CELL_STYLE) for value in values],
        ],
        colWidths=widths,
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.black),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, 0), 6),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
                ("TOPPADDING", (0, 1), (-1, 1), 12),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )

    _, height = table.wrapOn(canvas, RIGHT - LEFT, PAGE_HEIGHT)
    table.drawOn(canvas, LEFT, top - 16 - height)
    return top - 16 - height


def _draw_totals(canvas: Canvas, data: SuperbillPdfData, top: float) -> None:
    balance = data.total - data.amount_paid
    if balance < 0:
        balance = Decimal("0")

    label_x = LEFT + 6
    value_x = LEFT + 115

    # Six rows. Normally 34pt below the table and 21pt apart; when long
    # values have pushed the table down, the block tightens so it still ends
    # above the notice.
    available = top - (NOTICE_TOP + 14)
    gap = min(21.0, max(13.0, (available - 22) / 6))
    first_offset = min(34.0, max(14.0, available - gap * 5 - 4))
    y = top - first_offset

    rows = (
        ("TOTAL", format_money(data.total)),
        ("AMOUNT PAID", format_money(data.amount_paid)),
        ("BALANCE DUE", format_money(balance)),
    )
    for label, value in rows:
        canvas.setFont(FONT_BOLD, 9.5)
        canvas.setFillColor(INK)
        canvas.drawString(label_x, y, label)
        canvas.drawString(value_x, y, value)
        y -= gap

    canvas.setFont(FONT_BOLD, 9.5)
    canvas.drawString(label_x, y, "PAYMENT METHOD:")
    canvas.setFont(FONT, 9.5)
    canvas.drawString(value_x, y, data.payment_method.strip()[:40])
    y -= gap

    canvas.setFont(FONT_BOLD, 9.5)
    canvas.drawString(label_x, y, "DATE PAID")
    canvas.setFont(FONT, 9.5)
    canvas.drawString(label_x + 66, y + 1.5, format_date(data.date_paid))
    canvas.setLineWidth(0.5)
    canvas.setStrokeColor(INK)
    canvas.line(label_x + 56, y - 2, label_x + 150, y - 2)
    y -= gap

    if balance == 0:
        box = 7.5
        canvas.setLineWidth(0.8)
        canvas.rect(label_x, y - 1, box, box, stroke=1, fill=0)
        # The tick is drawn, not a font glyph, so every PDF viewer shows it.
        canvas.setLineWidth(1.1)
        tick = canvas.beginPath()
        tick.moveTo(label_x + 1.5, y + 2.8)
        tick.lineTo(label_x + 3.1, y + 1.0)
        tick.lineTo(label_x + 6.2, y + 5.6)
        canvas.drawPath(tick, stroke=1, fill=0)
        canvas.setFont(FONT_BOLD, 9.5)
        canvas.drawString(label_x + box + 4, y, "PAID IN FULL")


def _draw_notice(canvas: Canvas) -> None:
    top = NOTICE_TOP
    _rule(canvas, top)

    canvas.setFont(FONT_BOLD, 9.5)
    canvas.setFillColor(INK)
    canvas.drawString(LEFT, top - 22, "IMPORTANT NOTICE")

    _draw_paragraph(
        canvas,
        "<br/>".join(escape(line) for line in NOTICE_LINES),
        NOTICE_STYLE,
        LEFT,
        top - 30,
        RIGHT - LEFT,
    )


def _draw_footer(canvas: Canvas) -> None:
    band = 19.0

    canvas.setFillColor(BRAND_BROWN)
    path = canvas.beginPath()
    path.moveTo(0, 0)
    path.lineTo(298, 0)
    path.lineTo(308, band)
    path.lineTo(0, band)
    path.close()
    canvas.drawPath(path, stroke=0, fill=1)

    canvas.setFillColor(colors.black)
    path = canvas.beginPath()
    path.moveTo(305, 0)
    path.lineTo(PAGE_WIDTH, 0)
    path.lineTo(PAGE_WIDTH, band)
    path.lineTo(315, band)
    path.close()
    canvas.drawPath(path, stroke=0, fill=1)


def render_superbill_pdf(data: SuperbillPdfData) -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=1, pageCompression=1)
    canvas.setAuthor(LEGAL_NAME)
    if data.is_receipt:
        canvas.setTitle(f"Itemized Receipt {data.invoice_number}")
        canvas.setSubject("Itemized receipt / paid invoice")
    else:
        canvas.setTitle(f"Superbill {data.invoice_number}")
        canvas.setSubject("Superbill / paid invoice for out-of-network insurance reimbursement")

    _draw_header(canvas, data)
    y = _draw_parties(canvas, data)
    y = _draw_location(canvas, data, y)
    y = _draw_care_team(canvas, data, y)
    y = _draw_service_table(canvas, data, y)
    _draw_totals(canvas, data, y)
    _draw_notice(canvas)
    _draw_footer(canvas)

    canvas.showPage()
    canvas.save()

    return buffer.getvalue()
