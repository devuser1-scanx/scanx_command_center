from __future__ import annotations

import base64
import hashlib
import html
from datetime import date

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.api.dependencies.fax_portal import request_ip
from app.db.session import get_db
from app.services import fax_portal_prefill_link
from app.services.fax_portal_prefill_link import LinkError, NotVerifiedError

# Opened by the patient from the text we sent, not by a signed-in user: the
# signed token in the address is the credential. Opening the link only shows the
# consent question; nothing goes to Acuity until the patient answers (so a link
# previewer cannot trigger it). Yes and No stay locked until the patient enters
# the referral's date of birth, checked here on the server.
# The pages name no patient, since anyone holding the link can open them.
# Nothing is cached and no Referer is sent.
router = APIRouter(prefix="/fax-portal/book")

# Puts the dashes into the date of birth as it is typed, since phone number pads
# often have none. It leaves deleting and mid-text edits alone. It also writes
# the date picked in the calendar into the same field. The page still works
# without it: the digits alone are accepted.
_DOB_SCRIPT = (
    "var i=document.getElementById('dob');"
    "i.addEventListener('input',function(e){"
    "if((e.inputType||'').indexOf('delete')===0||i.selectionStart!==i.value.length)return;"
    # A one-digit month or day closed by hand gets its leading zero.
    "var v=i.value.replace(/[/]/g,'-').replace(/^([0-9])-/,'0$1-')"
    ".replace(/^([0-9]{2}-)([0-9])-/,'$10$2-');"
    "var d=v.replace(/[^0-9]/g,'').slice(0,8);"
    "i.value=d.slice(0,2)+(d.length>1?'-':'')+d.slice(2,4)+(d.length>3?'-':'')+d.slice(4);"
    "});"
    "var c=document.getElementById('pick');"
    # Desktop browsers open the calendar only when asked; phones open it on tap.
    "c.addEventListener('click',function(){try{c.showPicker()}catch(e){}});"
    "c.addEventListener('change',function(){var p=c.value.split('-');"
    "if(p.length===3)i.value=p[1]+'-'+p[2]+'-'+p[0];});"
)
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_DOB_SCRIPT.encode()).digest()).decode()

_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    # No outside content; the page's own styles and that one script only.
    "Content-Security-Policy": (
        f"default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{_SCRIPT_HASH}'; "
        "base-uri 'none'; frame-ancestors 'none'"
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
    # The date of birth check that unlocks Yes and No.
    ".dob{margin:0 0 12px;text-align:left}"
    ".dob .hint{margin:0 0 12px;font-size:13px;color:#6b6f78;text-align:center}"
    ".dob label{display:block;margin:0 0 6px;font-size:14px;font-weight:bold}"
    ".dob input{display:block;width:100%;min-height:48px;box-sizing:border-box;padding:12px;"
    "border:1px solid #cfc6b6;border-radius:10px;background:#fff;font:16px Arial,sans-serif;"
    "color:#2d2d2d}"
    # The calendar icon, with the browser's own date picker laid invisibly over it.
    ".field{position:relative}"
    ".dob .field input{padding-right:48px}"
    ".cal{position:absolute;right:0;top:0;width:48px;height:100%;display:flex;"
    "align-items:center;justify-content:center;color:#8b6f47;border-radius:10px}"
    ".cal:focus-within{outline:2px solid #8b6f47}"
    ".dob .field .cal input{position:absolute;left:0;top:0;width:100%;height:100%;"
    "min-height:0;padding:0;border:0;opacity:0;cursor:pointer}"
    ".verify{background:#8b6f47;border:1px solid #8b6f47;color:#fff}"
    ".error{margin:8px 0 0;font-size:13px;color:#b3261e}"
    ".verified{margin:0 0 4px;font-size:14px;font-weight:bold;color:#2e7d46}"
    "button:disabled{opacity:.45;cursor:not-allowed}"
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

_CALENDAR_ICON = (
    "<svg width='20' height='20' viewBox='0 0 24 24' fill='none' stroke='currentColor' "
    "stroke-width='2' stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'>"
    "<rect x='3' y='4' width='18' height='18' rx='2'/>"
    "<path d='M16 2v4M8 2v4M3 10h18'/></svg>"
)

_DOB_MISMATCH = "That date of birth does not match our records. Please try again."
_DOB_NEEDED = "Please enter your date of birth to continue."
_DOB_FORMAT = "Please enter your date of birth as MM-DD-YYYY."


def _consent(*, proof: str | None = None, error: str | None = None) -> str:
    """The consent box. Without `proof` it asks for the date of birth and Yes
    and No are locked."""
    if proof:
        check = "<p class='verified' role='status'>&#10003; Date of birth verified</p>"
        hidden = f"<input type='hidden' name='verified' value='{html.escape(proof)}'>"
        locked = ""
    else:
        message = f"<p class='error' role='alert'>{html.escape(error)}</p>" if error else ""
        check = (
            "<form class='dob' method='post'>"
            "<p class='hint'>To verify your identity, please enter your date of birth.</p>"
            "<label for='dob'>Date of birth</label>"
            "<div class='field'>"
            "<input id='dob' type='text' name='dob' placeholder='MM-DD-YYYY' "
            "inputmode='numeric' maxlength='10' autocomplete='off' required>"
            # No name: only the MM-DD-YYYY field above is sent.
            f"<span class='cal'>{_CALENDAR_ICON}"
            "<input id='pick' type='date' aria-label='Choose from a calendar' "
            f"min='1900-01-01' max='{date.today().isoformat()}'></span>"
            "</div>"
            f"{message}"
            "<button class='verify' type='submit'>Verify</button>"
            "</form>"
            f"<script>{_DOB_SCRIPT}</script>"
        )
        hidden = ""
        locked = " disabled"

    return (
        "<p class='ask'>ScanX Health requests your authorization to prefill your appointment "
        "form with your doctor&#39;s referred details.</p>"
        f"{check}"
        # No action: the answer is posted back to this same address.
        "<form method='post'>"
        f"{hidden}"
        f"<button class='yes' type='submit' name='consent' value='yes'{locked}>Yes</button>"
        f"<button class='no' type='submit' name='consent' value='no'{locked}>"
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

    return _page(_consent())


@router.post("/{token}", include_in_schema=False, response_model=None)
def answer_consent(
    token: str,
    request: Request,
    consent: str = Form(default=""),
    dob: str = Form(default=""),
    verified: str = Form(default=""),
    db: Session = Depends(get_db),
) -> RedirectResponse | HTMLResponse:
    ip_address = request_ip(request)
    user_agent = request.headers.get("user-agent")

    try:
        # Only a clear yes or no counts as an answer.
        if consent in ("yes", "no"):
            url = fax_portal_prefill_link.open_link(
                db,
                token,
                consent=consent == "yes",
                proof=verified,
                ip_address=ip_address,
                user_agent=user_agent,
            )

            # 303: the browser follows with a plain GET.
            return RedirectResponse(url, status_code=303, headers=_HEADERS)

        if dob and fax_portal_prefill_link.parse_dob(dob) is None:
            # A typing slip, not a guess: it does not use up a try.
            fax_portal_prefill_link.check_link(db, token)

            return _page(_consent(error=_DOB_FORMAT))

        if dob:
            proof = fax_portal_prefill_link.verify_dob(
                db, token, dob, ip_address=ip_address, user_agent=user_agent
            )

            return _page(_consent(proof=proof, error=None if proof else _DOB_MISMATCH))

        fax_portal_prefill_link.check_link(db, token)

        return _page(_consent())
    except NotVerifiedError:
        return _page(_consent(error=_DOB_NEEDED))
    except LinkError as error:
        db.rollback()

        return _unusable(error)
