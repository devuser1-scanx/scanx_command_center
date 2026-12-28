from __future__ import annotations

from datetime import date

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy.orm import Session

from app.api.dependencies.auth import (
    require_permission,
)
from app.db.prod_session import get_prod_db
from app.db.session import get_db
from app.models.auth import CCUser
from app.schemas.fax import (
    FaxReportLookupResponse,
    SendFaxResponse,
)
from app.schemas.image_invoices import ImageInvoiceResponse
from app.schemas.image_requests import ImageRequestResponse
from app.schemas.mail import SendMailResponse
from app.schemas.patients import (
    ManualCheckInResponse,
    PatientProfileResponse,
    PatientSearchResponse,
)
from app.schemas.pcp_form_links import (
    PcpFormLinkResponse,
)
from app.schemas.report_links import (
    ReportLinkResponse,
)
from app.schemas.reschedule_links import (
    RescheduleLinkResponse,
)
from app.schemas.scrotal_form_links import (
    ScrotalFormLinkResponse,
)
from app.schemas.sms import (
    SendSmsResponse,
    SmsPrefillResponse,
)
from app.schemas.superbills import (
    DocumentType,
    Icd10OptionsResponse,
    PcpSearchResponse,
    SuperbillForm,
    SuperbillPrefillResponse,
    SuperbillSendResponse,
)
from app.schemas.transvag_form_links import (
    TransvagFormLinkResponse,
)
from app.services.fax import (
    lookup_patient_report,
    send_patient_fax,
)
from app.services.image_invoices import (
    get_image_invoice_status,
    send_image_invoice,
)
from app.services.image_requests import request_sonographer_images
from app.services.mail import (
    send_patient_mail,
)
from app.services.manual_checkin import (
    manual_check_in_patient,
)
from app.services.patients import (
    get_patient_profile,
    search_patients,
)
from app.services.pcp_form_links import (
    create_pcp_form_link_for_appointment,
)
from app.services.pcp_lookup import (
    search_pcp,
)
from app.services.report_links import (
    create_report_link_for_appointment,
)
from app.services.reschedule_links import (
    create_reschedule_link_for_appointment,
)
from app.services.scrotal_form_links import (
    create_scrotal_form_link_for_appointment,
)
from app.services.sms import (
    get_sms_prefill,
    send_patient_sms,
)
from app.services.superbills import (
    get_superbill_icd10_options,
    get_superbill_prefill,
    render_superbill_preview,
    send_superbill,
)
from app.services.transvag_form_links import (
    create_transvag_form_link_for_appointment,
)

router = APIRouter(prefix="/patients")


@router.get(
    "/search",
    response_model=PatientSearchResponse,
)
def search_patients_route(
    q: str | None = Query(default=None),
    day: date | None = Query(
        default=None,
        alias="date",
    ),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.search")),
) -> PatientSearchResponse:
    return search_patients(
        prod_db,
        query=q,
        day=day or date.today(),
    )


@router.get(
    "/{appointment_id}",
    response_model=PatientProfileResponse,
)
def get_patient_profile_route(
    appointment_id: str,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.view")),
) -> PatientProfileResponse:
    return get_patient_profile(
        prod_db,
        appointment_id,
    )


@router.post(
    "/{appointment_id}/manual-check-in",
    response_model=ManualCheckInResponse,
)
def manual_check_in_route(
    appointment_id: str,
    request: Request,
    db: Session = Depends(get_db),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("appointments.update")),
) -> ManualCheckInResponse:
    return manual_check_in_patient(
        db,
        prod_db,
        appointment_id=appointment_id,
        actor=current_user,
        ip_address=(request.client.host if request.client else None),
        user_agent=(request.headers.get("user-agent")),
    )


@router.get(
    "/{appointment_id}/fax/report",
    response_model=(FaxReportLookupResponse),
)
def lookup_patient_report_route(
    appointment_id: str,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.fax")),
) -> FaxReportLookupResponse:
    return lookup_patient_report(
        prod_db,
        appointment_id,
    )


@router.post(
    "/{appointment_id}/fax",
    response_model=SendFaxResponse,
)
def send_fax_route(
    appointment_id: str,
    destination_number: str = Form(...),
    subject: str | None = Form(default=None),
    include_report: bool = Form(True),
    files: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.fax")),
) -> SendFaxResponse:
    return send_patient_fax(
        db,
        prod_db,
        appointment_id=appointment_id,
        destination_number=(destination_number),
        subject=subject,
        include_report=include_report,
        uploaded_files=files,
        actor=current_user,
    )


@router.post(
    "/{appointment_id}/mail",
    response_model=SendMailResponse,
)
def send_mail_route(
    appointment_id: str,
    to: str = Form(...),
    cc: str | None = Form(default=None),
    bcc: str | None = Form(default=None),
    subject: str = Form(...),
    body_html: str = Form(...),
    include_report: bool = Form(True),
    files: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.mail")),
) -> SendMailResponse:
    return send_patient_mail(
        db,
        prod_db,
        appointment_id=appointment_id,
        to_addresses=to,
        cc_addresses=cc,
        bcc_addresses=bcc,
        subject=subject,
        body_html=body_html,
        include_report=include_report,
        uploaded_files=files,
        actor=current_user,
    )


@router.get(
    "/{appointment_id}/sms/prefill",
    response_model=SmsPrefillResponse,
)
def get_sms_prefill_route(
    appointment_id: str,
    db: Session = Depends(get_db),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.sms")),
) -> SmsPrefillResponse:
    return get_sms_prefill(
        db,
        prod_db,
        appointment_id,
    )


@router.post(
    "/{appointment_id}/sms",
    response_model=SendSmsResponse,
)
def send_sms_route(
    appointment_id: str,
    purpose: str = Form(...),
    destination_number: str = Form(...),
    body: str = Form(...),
    db: Session = Depends(get_db),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.sms")),
) -> SendSmsResponse:
    return send_patient_sms(
        db,
        prod_db,
        appointment_id=appointment_id,
        purpose=purpose,
        destination_number=(destination_number),
        body=body,
        actor=current_user,
    )


@router.get(
    "/{appointment_id}/image-invoice",
    response_model=ImageInvoiceResponse | None,
)
def get_image_invoice_route(
    appointment_id: str,
    db: Session = Depends(get_db),
    current_user: CCUser = Depends(require_permission("patients.image_invoice")),
) -> ImageInvoiceResponse | None:
    return get_image_invoice_status(db, appointment_id)


@router.post(
    "/{appointment_id}/image-invoice",
    response_model=ImageInvoiceResponse,
)
def send_image_invoice_route(
    appointment_id: str,
    request: Request,
    db: Session = Depends(get_db),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.image_invoice")),
) -> ImageInvoiceResponse:
    return send_image_invoice(
        db,
        prod_db,
        appointment_id=appointment_id,
        actor=current_user,
        ip_address=(request.client.host if request.client else None),
        user_agent=request.headers.get("user-agent"),
    )


@router.post(
    "/{appointment_id}/image-request",
    response_model=ImageRequestResponse,
)
def request_sonographer_images_route(
    appointment_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: CCUser = Depends(require_permission("patients.image_request")),
) -> ImageRequestResponse:
    """Notify sonographer to send images: the notification service posts its
    "Send Images to Patient" card in Google Chat. 201 when a card was posted,
    200 when an open card for the appointment already exists."""
    result = request_sonographer_images(
        db,
        appointment_id=appointment_id,
        actor=current_user,
        ip_address=(request.client.host if request.client else None),
        user_agent=request.headers.get("user-agent"),
    )

    response.status_code = 201 if result.status == "posted" else 200

    return result


@router.get(
    "/{appointment_id}/superbill/prefill",
    response_model=SuperbillPrefillResponse,
)
def get_superbill_prefill_route(
    appointment_id: str,
    document_type: DocumentType = Query(default="superbill"),
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.view")),
) -> SuperbillPrefillResponse:
    return get_superbill_prefill(
        prod_db, appointment_id=appointment_id, document_type=document_type
    )


@router.get(
    "/{appointment_id}/superbill/pcp-search",
    response_model=PcpSearchResponse,
)
def search_superbill_pcp_route(
    appointment_id: str,
    name: str | None = Query(default=None, max_length=120),
    npi: str | None = Query(default=None, max_length=20),
    state: str | None = Query(default="TX", max_length=2),
    city: str | None = Query(default=None, max_length=60),
    current_user: CCUser = Depends(require_permission("patients.view")),
) -> PcpSearchResponse:
    # appointment_id only scopes the URL; the search sends provider names or
    # an NPI to the public registry, never patient data.
    return search_pcp(name=name, npi=npi, state=state, city=city)


@router.get(
    "/{appointment_id}/superbill/icd10-options",
    response_model=Icd10OptionsResponse,
)
def get_superbill_icd10_options_route(
    appointment_id: str,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.view")),
) -> Icd10OptionsResponse:
    return get_superbill_icd10_options(prod_db, appointment_id=appointment_id)


@router.post(
    "/{appointment_id}/superbill/preview",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def preview_superbill_route(
    appointment_id: str,
    payload: SuperbillForm,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.view")),
) -> Response:
    filename, pdf = render_superbill_preview(
        prod_db,
        appointment_id=appointment_id,
        form=payload,
    )

    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post(
    "/{appointment_id}/superbill/send",
    response_model=SuperbillSendResponse,
)
def send_superbill_route(
    appointment_id: str,
    payload: SuperbillForm,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.view")),
) -> SuperbillSendResponse:
    return send_superbill(
        prod_db,
        appointment_id=appointment_id,
        form=payload,
        actor=current_user,
    )


@router.post(
    "/{appointment_id}/report-link",
    response_model=ReportLinkResponse,
)
def create_report_link_route(
    appointment_id: str,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.sms")),
) -> ReportLinkResponse:
    return create_report_link_for_appointment(
        prod_db,
        appointment_id=(appointment_id),
    )


@router.post(
    "/{appointment_id}/reschedule-link",
    response_model=(RescheduleLinkResponse),
)
def create_reschedule_link_route(
    appointment_id: str,
    current_user: CCUser = Depends(require_permission("patients.sms")),
) -> RescheduleLinkResponse:
    return create_reschedule_link_for_appointment(appointment_id=(appointment_id))


@router.post(
    "/{appointment_id}/pcp-form-link",
    response_model=PcpFormLinkResponse,
)
def create_pcp_form_link_route(
    appointment_id: str,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.sms")),
) -> PcpFormLinkResponse:
    return create_pcp_form_link_for_appointment(
        prod_db,
        appointment_id=(appointment_id),
    )


@router.post(
    "/{appointment_id}/scrotal-form-link",
    response_model=(ScrotalFormLinkResponse),
)
def create_scrotal_form_link_route(
    appointment_id: str,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.sms")),
) -> ScrotalFormLinkResponse:
    return create_scrotal_form_link_for_appointment(
        prod_db,
        appointment_id=(appointment_id),
    )


@router.post(
    "/{appointment_id}/transvag-form-link",
    response_model=(TransvagFormLinkResponse),
)
def create_transvag_form_link_route(
    appointment_id: str,
    prod_db: Session = Depends(get_prod_db),
    current_user: CCUser = Depends(require_permission("patients.sms")),
) -> TransvagFormLinkResponse:
    return create_transvag_form_link_for_appointment(
        prod_db,
        appointment_id=(appointment_id),
    )
