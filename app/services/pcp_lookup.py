"""Primary care provider lookup in the NPPES NPI Registry, for the superbill.

Staff search by the PCP name (prefilled from intake, or typed) or by an NPI;
every match is returned for staff to pick from, even a single one. Nothing is
selected or stored automatically.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, status

from app.integrations.nppes_client import (
    NppesApiError,
    NppesQueryError,
    search_npi_registry,
)
from app.schemas.superbills import PcpSearchResponse, PcpSearchResult
from app.services.superbills import clean_pcp_name, format_phone

logger = logging.getLogger(__name__)

SEARCH_LIMIT = 50
DEFAULT_STATE = "TX"

# Credentials, degrees and suffixes typed after (or around) a name. Compared
# upper-case with dots and hyphens removed: "M.D." -> "MD", "PA-C" -> "PAC".
_CREDENTIALS = frozenset(
    {
        "MD", "DO", "NP", "FNP", "FNPC", "FNPBC", "APRN", "ARNP", "PA", "PAC",
        "DNP", "RN", "BSN", "MSN", "CNM", "ND", "DC", "MBBS", "PHD", "DPM",
        "OD", "DDS", "DMD", "PHARMD", "MPH", "MBA", "MS", "ANP", "AGNP",
        "AGNPC", "AGPCNP", "WHNP", "PNP", "CPNP", "CRNP", "PMHNP", "FACP",
        "FACOI", "FACC", "FACOG", "FACG", "FAAFP", "FAAP", "DABFM", "CCD",
        "BC", "JR", "SR", "II", "III", "IV",
    }
)  # fmt: skip
# "Do" is also a surname, so DO is only dropped when a name is left over
# that still has a first and last name.
_AMBIGUOUS_CREDENTIALS = frozenset({"DO"})

_TITLE_PREFIX = re.compile(r"^(?:dr|dra|doctor)(?:\.\s*|\s+)", re.IGNORECASE)
_SPACED_DASH = re.compile(r"\s+[-–—]\s+")
_NAME_CHARS = re.compile(r"[^A-Za-z' -]+")

_ORGANIZATION_WORDS = frozenset(
    {
        "clinic", "clinica", "clinics", "medical", "medicine", "center",
        "centre", "health", "healthcare", "pllc", "llc", "inc", "group",
        "associates", "hospital", "consultorio", "institute", "practice",
        "physicians", "care", "team", "partners", "fertility", "imaging",
        "ivf", "services", "specialists", "pediatrics", "obgyn",
    }
)  # fmt: skip

# Upper-case words kept upper-case when NPPES organization names are re-cased.
_KEEP_UPPER = frozenset(
    {
        "PLLC", "LLC", "LLP", "PC", "PA", "MD", "DO", "NP", "USA", "DFW",
        "II", "III", "IV", "OB", "GYN", "OBGYN",
    }
)  # fmt: skip

# Taxonomies that look like primary care, ranked first.
_PRIMARY_CARE_TAXONOMIES = frozenset(
    {
        "internal medicine",
        "pediatrics",
        "general practice",
        "nurse practitioner",
        "nurse practitioner, adult health",
        "physician assistant",
        "physician assistant, medical",
    }
)

# Cyrillic letters that look like Latin ones; patients sometimes type them.
_CONFUSABLES = str.maketrans(
    {
        "А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "К": "K", "М": "M",
        "О": "O", "Р": "P", "Т": "T", "Х": "X", "а": "a", "с": "c", "е": "e",
        "о": "o", "р": "p", "х": "x", "у": "y", "і": "i",
    }
)  # fmt: skip


@dataclass(frozen=True)
class ParsedName:
    first: str
    last: str
    middle: tuple[str, ...]
    credentials: frozenset[str]
    organization: str  # set instead of first/last when the name is a practice


@dataclass(frozen=True)
class SearchStep:
    criteria: dict[str, str | int]
    searched: str
    note: str | None  # shown when this step (a fallback) produced the results


def _to_ascii(value: str) -> str:
    value = value.translate(_CONFUSABLES)
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _credential_key(token: str) -> str:
    return re.sub(r"[.\-]", "", token).upper()


def _is_credential_part(part: str) -> bool:
    tokens = part.split()
    return bool(tokens) and all(_credential_key(t) in _CREDENTIALS for t in tokens)


def _looks_like_organization(value: str) -> bool:
    words = set(re.sub(r"[^a-z]+", " ", value.lower()).split())
    return bool(words & _ORGANIZATION_WORDS)


def parse_provider_name(raw: str) -> ParsedName | None:
    """Split a free-text provider name into first/last name and credentials,
    or detect a practice name. None when nothing searchable is left.

    "Dr. Derek Lin, MD" -> Derek / Lin, {MD}
    "Taboada, Carlos Alberto" -> Carlos / Taboada
    "Iliuva Ramirez Martinez - Clinica Guadalupe Medical Center" -> Iliuva / Martinez
    "Consultorio Medico Hispano" -> organization
    """
    value = _to_ascii(clean_pcp_name(raw))
    value = _TITLE_PREFIX.sub("", value).strip()

    if not value:
        return None

    # "Person - Practice" or "Practice - Branch": the first half is the name.
    pieces = _SPACED_DASH.split(value)
    if len(pieces) > 1 and len(pieces[0].split()) >= 2:
        value = pieces[0]

    if _looks_like_organization(value):
        organization = " ".join(_NAME_CHARS.sub(" ", value).split())
        if len(organization) < 2:
            return None
        return ParsedName("", "", (), frozenset(), organization)

    credentials: set[str] = set()
    name_parts: list[str] = []

    for part in (p.strip() for p in value.split(",")):
        if not part:
            continue
        if _is_credential_part(part):
            credentials.update(_credential_key(t) for t in part.split())
        else:
            name_parts.append(part)

    if not name_parts:
        return None

    if len(name_parts) >= 2:
        # "Last, First Middle"
        last_tokens = _NAME_CHARS.sub(" ", name_parts[0]).split()
        given_tokens = _NAME_CHARS.sub(" ", name_parts[1]).split()
        tokens = given_tokens + last_tokens
        first_count = len(given_tokens)
    else:
        tokens = _NAME_CHARS.sub(" ", name_parts[0]).split()
        first_count = 1

    # Trailing credentials typed without a comma: "Lane Thaut DO", "Humberto Lopez Jr MD".
    while len(tokens) > 1 and _credential_key(tokens[-1]) in _CREDENTIALS:
        key = _credential_key(tokens[-1])
        if key in _AMBIGUOUS_CREDENTIALS and len(tokens) <= 2:
            break
        credentials.add(key)
        tokens.pop()

    tokens = [t.strip("'-") for t in tokens if t.strip("'-")]

    if not tokens:
        return None

    if len(tokens) == 1:
        return ParsedName("", tokens[0], (), frozenset(credentials), "")

    if len(name_parts) >= 2 and first_count < len(tokens):
        first = tokens[0]
        last = " ".join(tokens[first_count:])
        middle = tuple(tokens[1:first_count])
    else:
        first = tokens[0]
        last = tokens[-1]
        middle = tuple(tokens[1:-1])

    return ParsedName(first, last, middle, frozenset(credentials), "")


def _where(state: str, city: str) -> str:
    if city and state:
        return f" in {city}, {state}"
    if state:
        return f" in {state}"
    if city:
        return f" in {city}"
    return " in all states"


def _search_plan(parsed: ParsedName, *, state: str, city: str) -> list[SearchStep]:
    base: dict[str, str | int] = {"limit": SEARCH_LIMIT}
    located: dict[str, str | int] = {**base, "state": state, "city": city}
    where = _where(state, city)
    steps: list[SearchStep] = []

    def organization_steps(name: str) -> None:
        criteria = {"enumeration_type": "NPI-2", "organization_name": f"{name}*"}
        steps.append(SearchStep({**located, **criteria}, f'practice "{name}"{where}', None))
        if state or city:
            steps.append(
                SearchStep(
                    {**base, **criteria},
                    f'practice "{name}" in all states',
                    f"No match{where}; showing matches from all states.",
                )
            )

    if parsed.organization:
        organization_steps(parsed.organization)
        return steps

    person = {"enumeration_type": "NPI-1"}

    if not parsed.first:
        steps.append(
            SearchStep(
                {**located, **person, "last_name": parsed.last},
                f'last name "{parsed.last}"{where}',
                None,
            )
        )
        organization_steps(parsed.last)
        return steps

    full = f'"{parsed.first} {parsed.last}"'
    steps.append(
        SearchStep(
            {**located, **person, "first_name": parsed.first, "last_name": parsed.last},
            f"{full}{where}",
            None,
        )
    )

    if state or city:
        steps.append(
            SearchStep(
                {**base, **person, "first_name": parsed.first, "last_name": parsed.last},
                f"{full} in all states",
                f"No match{where}; showing matches from all states.",
            )
        )

    # Typo in the last name ("Donepud" for "Donepudi"): match on its start.
    if len(parsed.last) >= 5:
        prefix = parsed.last[: len(parsed.last) - 2]
        steps.append(
            SearchStep(
                {**located, **person, "first_name": parsed.first, "last_name": f"{prefix}*"},
                f'first name "{parsed.first}", last name starting "{prefix}"{where}',
                f'No exact match for {full}; showing names starting "{parsed.first} {prefix}".',
            )
        )

    # Two surnames ("Jeyca Esteli Marin Alvarez"): the registry may hold either.
    # Middle initials ("Robert J Kiltz") are not surnames.
    if parsed.middle and len(parsed.middle[-1]) >= 3:
        alt_last = parsed.middle[-1]
        steps.append(
            SearchStep(
                {**located, **person, "first_name": parsed.first, "last_name": alt_last},
                f'"{parsed.first} {alt_last}"{where}',
                f'No exact match for {full}; showing matches for "{parsed.first} {alt_last}".',
            )
        )

    return steps


# A letter that starts a word part: after a non-letter/digit ("15th" stays
# lower), or after a one-letter prefix and an apostrophe ("O'Brien", but
# "Women's" keeps its s).
_WORD_START = re.compile(r"(?<![A-Za-z0-9'])[a-z]|(?<=(?<![a-z])[a-z]')[a-z]")


def _title(value: str) -> str:
    words = []
    for word in value.split():
        bare = re.sub(r"[^A-Za-z]", "", word).upper()
        if bare in _KEEP_UPPER:
            words.append(word.upper())
        else:
            words.append(_WORD_START.sub(lambda m: m.group().upper(), word.lower()))
    return " ".join(words)


def _clean(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text in {"--", "-"} else text


def _location_address(result: dict[str, Any]) -> dict[str, Any]:
    addresses = [a for a in result.get("addresses") or [] if isinstance(a, dict)]
    for address in addresses:
        if address.get("address_purpose") == "LOCATION":
            return address
    return addresses[0] if addresses else {}


def _primary_taxonomy(result: dict[str, Any]) -> str:
    taxonomies = [t for t in result.get("taxonomies") or [] if isinstance(t, dict)]
    for taxonomy in taxonomies:
        if taxonomy.get("primary"):
            return _clean(taxonomy.get("desc"))
    return _clean(taxonomies[0].get("desc")) if taxonomies else ""


def _format_address(address: dict[str, Any]) -> str:
    street = _title(_clean(address.get("address_1")))
    city = _title(_clean(address.get("city")))
    state = _clean(address.get("state")).upper()
    postal = _clean(address.get("postal_code"))[:5]
    region = " ".join(part for part in (state, postal) if part)
    return ", ".join(part for part in (street, city, region) if part)


def _to_result(result: dict[str, Any]) -> PcpSearchResult | None:
    basic = result.get("basic") or {}
    npi = _clean(result.get("number"))

    if not npi or _clean(basic.get("status")).upper() not in ("", "A"):
        return None

    credential = _clean(basic.get("credential")) or None

    if result.get("enumeration_type") == "NPI-2":
        kind = "organization"
        name = _title(_clean(basic.get("organization_name")))
        credential = None
    else:
        kind = "individual"
        name = " ".join(
            part
            for part in (
                _title(_clean(basic.get("first_name"))),
                _title(_clean(basic.get("last_name"))),
                _clean(basic.get("name_suffix")),
            )
            if part
        )

    if not name:
        return None

    address = _location_address(result)

    return PcpSearchResult(
        npi=npi,
        kind=kind,
        display_name=f"{name}, {credential}" if credential else name,
        credential=credential,
        specialty=_primary_taxonomy(result) or None,
        phone=format_phone(_clean(address.get("telephone_number"))) or None,
        address=_format_address(address) or None,
    )


def _letters(value: str) -> str:
    return re.sub(r"[^a-z]", "", value.lower())


def _score(raw: dict[str, Any], result: PcpSearchResult, parsed: ParsedName, state: str) -> int:
    basic = raw.get("basic") or {}
    score = 0

    if parsed.organization:
        if _letters(_clean(basic.get("organization_name"))) == _letters(parsed.organization):
            score += 4
    else:
        last_match = _letters(_clean(basic.get("last_name"))) == _letters(parsed.last)
        first_match = _letters(_clean(basic.get("first_name"))) == _letters(parsed.first)
        if last_match and first_match:
            score += 4
        elif last_match:
            score += 2

        if (
            parsed.credentials
            and result.credential
            and _credential_key(result.credential.replace(" ", "")) in parsed.credentials
        ):
            score += 1

    specialty = (result.specialty or "").lower()
    if (
        specialty in _PRIMARY_CARE_TAXONOMIES
        or "family" in specialty
        or "primary care" in specialty
    ):
        score += 1

    if state and _clean(_location_address(raw).get("state")).upper() == state:
        score += 1

    return score


def _ranked(
    raw_results: list[dict[str, Any]], parsed: ParsedName | None, state: str
) -> list[PcpSearchResult]:
    scored: list[tuple[int, str, PcpSearchResult]] = []
    seen: set[str] = set()

    for raw in raw_results:
        result = _to_result(raw)
        if result is None or result.npi in seen:
            continue
        seen.add(result.npi)
        score = _score(raw, result, parsed, state) if parsed else 0
        scored.append((score, result.display_name, result))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [result for _, _, result in scored]


def _valid_npi(npi: str) -> bool:
    """NPI check digit: Luhn over the 9-digit base with the 80840 prefix."""
    digits = [int(d) for d in "80840" + npi[:9]]
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 0:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return (10 - total % 10) % 10 == int(npi[9])


def _run(criteria: dict[str, str | int]) -> list[dict[str, Any]]:
    try:
        return search_npi_registry(**criteria)
    except NppesQueryError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"NPI Registry: {exc}",
        ) from exc
    except NppesApiError as exc:
        logger.warning("NPI Registry lookup failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "The NPI Registry could not be reached. "
                "Try again, or enter the PCP details manually."
            ),
        ) from exc


def search_pcp(
    *,
    name: str | None = None,
    npi: str | None = None,
    state: str | None = DEFAULT_STATE,
    city: str | None = None,
) -> PcpSearchResponse:
    """Search the NPI Registry by NPI (exact) or by provider name.

    Name searches try the most specific query first and fall back (all
    states, last-name prefix, second surname, practice name) only when it
    finds nothing; the note on the step that matched says what was relaxed.
    """
    npi_digits = re.sub(r"\D", "", npi or "")
    state_code = (state or "").strip().upper()
    city_name = " ".join(_to_ascii(city or "").split())

    if npi_digits:
        if len(npi_digits) != 10:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="An NPI has exactly 10 digits.",
            )
        if not _valid_npi(npi_digits):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{npi_digits} is not a valid NPI (the check digit does not match).",
            )

        results = _ranked(_run({"number": npi_digits}), None, state_code)
        return PcpSearchResponse(
            searched=f"NPI {npi_digits}",
            results=results,
            truncated=False,
            message=None if results else f"No provider has NPI {npi_digits} in the NPI Registry.",
        )

    parsed = parse_provider_name(name or "")

    if parsed is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter the provider's name (first and last name works best) or an NPI.",
        )

    steps = _search_plan(parsed, state=state_code, city=city_name)

    for step in steps:
        raw_results = _run(step.criteria)
        results = _ranked(raw_results, parsed, state_code)

        if results:
            truncated = len(raw_results) >= SEARCH_LIMIT
            message = step.note
            if truncated:
                hint = (
                    f"Showing the first {SEARCH_LIMIT} matches. "
                    "Add the first name or a city to narrow the search."
                )
                message = f"{message} {hint}" if message else hint
            return PcpSearchResponse(
                searched=step.searched,
                results=results,
                truncated=truncated,
                message=message,
            )

    return PcpSearchResponse(
        searched=steps[0].searched,
        results=[],
        truncated=False,
        message=(
            f"No matches in the NPI Registry for {steps[0].searched}. Check the spelling, "
            "try a different spelling or only the last name, or enter the details manually."
        ),
    )
