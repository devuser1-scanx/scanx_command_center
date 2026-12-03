from __future__ import annotations

import html

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.api.dependencies.fax_portal import request_ip
from app.db.session import get_db
from app.services import fax_portal_prefill_link
from app.services.fax_portal_prefill_link import LinkError

# Opened by the patient from the text we sent, not by a signed-in user: the
# signed token in the address is the credential. Opening the link only shows the
# consent question; nothing goes to Acuity until the patient answers (so a link
# previewer cannot trigger it). The pages name no patient, since anyone holding
# the link can open them. Nothing is cached and no Referer is sent.
router = APIRouter(prefix="/fax-portal/book")

_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    # No scripts or outside content; the page's own styles only.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
    ),
}

_STYLE = (
    "body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;"
    "padding:16px;box-sizing:border-box;background:#4a443c;font-family:Arial,sans-serif;"
    "color:#2d2d2d}"
    ".box{background:#fff;border-radius:16px;padding:28px 22px;max-width:380px;width:100%;"
    "text-align:center;box-shadow:0 12px 40px rgba(0,0,0,.25)}"
    ".brand{margin:0 0 14px;color:#8b6f47;font-size:14px;font-weight:bold}"
    "p{font-size:15px;line-height:1.5;margin:0 0 20px}"
    ".ask{font-size:17px;font-weight:bold}"
    "button{display:block;width:100%;padding:14px;border-radius:10px;font-size:16px;"
    "font-weight:bold;cursor:pointer;margin-top:10px}"
    ".yes{background:#2f6fc0;border:1px solid #2f6fc0;color:#fff}"
    ".no{background:#fff;border:1px solid #cfc6b6;color:#2d2d2d}"
    ".note{font-size:12px;color:#6b6f78;margin:18px 0 0}"
    # What happens after either answer: a panel of three numbered steps joined by a
    # line, so it reads as a sequence that starts once a button is tapped.
    ".next{margin:24px 0 0;padding:16px 16px 4px;background:#faf8f3;"
    "border:1px solid #eadfcb;border-radius:12px;text-align:left}"
    ".next h2{margin:0 0 14px;font-size:15px;color:#8b6f47}"
    ".steps{list-style:none;margin:0;padding:0}"
    ".steps li{position:relative;min-height:30px;padding:0 0 18px 44px}"
    ".steps .n{position:absolute;left:0;top:0;display:flex;align-items:center;"
    "justify-content:center;width:30px;height:30px;border-radius:50%;background:#8b6f47;"
    "color:#fff;font-size:14px;font-weight:bold}"
    ".steps li:not(:last-child)::before{content:'';position:absolute;left:14px;top:34px;"
    "bottom:4px;width:2px;background:#d9cdb8}"
    # Padded so a one-line title sits level with its number.
    ".steps b{display:block;padding-top:5px;font-size:14px;line-height:20px;color:#2d2d2d}"
)

_CONSENT = (
    "<p class='ask'>ScanX Health requests your authorization to prefill your appointment "
    "form with your doctor&#39;s referred details.</p>"
    # No action: the answer is posted back to this same address.
    "<form method='post'>"
    "<button class='yes' type='submit' name='consent' value='yes'>Yes</button>"
    "<button class='no' type='submit' name='consent' value='no'>"
    "No, I&#39;ll fill it in myself</button>"
    "</form>"
    "<section class='next'>"
    "<h2>Next Steps</h2>"
    "<ol class='steps'>"
    "<li><span class='n'>1</span><b>Select date and time</b></li>"
    "<li><span class='n'>2</span><b>Review appointment form</b></li>"
    "<li><span class='n'>3</span><b>Complete Payment</b></li>"
    "</ol>"
    "</section>"
    f"<p class='note'>Link expires in {fax_portal_prefill_link.TOKEN_DAYS} days.</p>"
)


def _page(content: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<meta name='robots' content='noindex, nofollow'>"
        f"<title>ScanX Health</title><style>{_STYLE}</style></head>"
        f"<body><main class='box'><div class='brand'>ScanX Health</div>{content}</main>"
        "</body></html>",
        status_code=status_code,
        headers=_HEADERS,
    )


def _unusable(error: LinkError) -> HTMLResponse:
    return _page(f"<p>{html.escape(error.message)}</p>", 410)


@router.get("/{token}", include_in_schema=False, response_model=None)
def ask_for_consent(token: str, db: Session = Depends(get_db)) -> HTMLResponse:
    try:
        fax_portal_prefill_link.check_link(db, token)
    except LinkError as error:
        return _unusable(error)

    return _page(_CONSENT)


@router.post("/{token}", include_in_schema=False, response_model=None)
def answer_consent(
    token: str,
    request: Request,
    consent: str = Form(default=""),
    db: Session = Depends(get_db),
) -> RedirectResponse | HTMLResponse:
    try:
        # Only a clear yes or no counts; anything else asks again.
        if consent not in ("yes", "no"):
            fax_portal_prefill_link.check_link(db, token)

            return _page(_CONSENT)

        url = fax_portal_prefill_link.open_link(
            db,
            token,
            consent=consent == "yes",
            ip_address=request_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except LinkError as error:
        db.rollback()

        return _unusable(error)

    # 303: the browser follows with a plain GET.
    return RedirectResponse(url, status_code=303, headers=_HEADERS)
