"""Short list of ICD-10 codes per exam, for the superbill's "Find ICD-10 Code".

Used when the intake reason is "Other" or has no mapped code: staff see the
exam's likely codes, those matching the patient's own words first, and pick.
Nothing is selected automatically, and codes outside the list stay allowed.

Lists are per exam rather than per CPT because one CPT covers several exams
(76705 is gallbladder, liver and spleen). An exam's list is its mapped codes
(EXAM_REASON_CODES) followed by EXAM_SHORTLISTS. To add a code, add it here
and its official description to ICD10_DESCRIPTIONS.

Matching runs here, on our server: the patient's words are health information
and are never sent to an outside service.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from app.services.superbill_icd10 import (
    EXAM_REASON_CODES,
    ICD10_DESCRIPTIONS,
    clean_text,
    match_key,
)

_GYNECOLOGY = (
    "R10.20", "R10.21", "R10.22", "R10.23", "R10.24", "R10.31", "R10.32", "N94.6", "N94.10",
    "N92.0", "N92.1", "N92.6", "N93.9", "N95.0", "N91.2", "N83.201", "N83.202", "N83.209",
    "N84.0", "D25.9", "E28.2", "N80.9", "N85.00", "N85.2", "N85.9", "N97.9", "R19.00", "O20.9",
    "Z32.01", "O36.80X0",
)  # fmt: skip

_FERTILITY = (
    "N97.0", "N97.1", "N97.2", "N97.8", "N97.9", "N96", "E28.2", "E28.39", "N91.2", "N92.6",
    "N83.201", "N83.202", "N83.209", "N84.0", "D25.9", "N80.9", "Z31.84", "Z31.89",
)  # fmt: skip

EXAM_SHORTLISTS: dict[str, tuple[str, ...]] = {
    "Transvaginal Ultrasound": _GYNECOLOGY,
    "Abdominal Arteries & Veins Ultrasound": (
        "I10", "I70.0", "I70.1", "I71.40", "I77.4", "K55.1", "K76.6", "K76.9", "I81", "I72.2",
        "I72.8", "R10.9", "R10.13", "R10.84", "R63.4", "R93.5",
    ),
    "Abdominal Ultrasound (Complete)": (
        "R10.10", "R10.11", "R10.12", "R10.13", "R10.30", "R10.31", "R10.32", "R10.33", "R10.84",
        "R14.3", "R11.0", "R11.2", "R63.4", "R16.0", "R16.1", "R16.2", "R18.8", "R19.00", "R74.8",
        "R94.5", "R93.2", "R93.5", "K76.0", "K80.20", "K30", "D69.6",
    ),
    "Abdominal Veins Ultrasound": (
        "K74.60", "K74.00", "K70.30", "K76.0", "I81", "I82.0", "I85.00", "R18.8", "R16.0", "R16.1",
        "R16.2", "R17", "R74.01", "R10.9", "R10.11", "R93.2", "B18.1", "B18.2", "D69.6",
    ),
    "Aorta / AAA Screening Ultrasound": (
        "Z82.49", "F17.210", "I71.40", "I71.41", "I71.42", "I71.43", "I77.811", "I70.0", "I10",
        "E78.5", "R10.9", "R19.00", "R93.5",
    ),
    "Axilla (Underarm) Ultrasound": (
        "R22.31", "R22.32", "R22.33", "R59.9", "M79.621", "M79.622", "N63.31", "N63.32", "L02.411",
        "L02.412", "L03.111", "L03.112", "L73.2", "L72.0", "L72.9", "D17.21", "D17.22", "Z85.3",
    ),
    "Back Soft-Tissue Ultrasound": (
        "M54.50", "M54.6", "M79.18", "M62.830", "L03.312", "L72.0", "L72.3", "D17.1", "S20.229A",
        "S30.0XXA",
    ),
    "Baseline AFC Ultrasound": _FERTILITY,
    "Buttock Soft-Tissue Ultrasound": (
        "L02.31", "L03.317", "L05.01", "L05.91", "L72.0", "L72.3", "L72.9", "D17.1", "S30.0XXA",
        "M25.551", "M25.552", "M54.30",
    ),
    "Carotid Artery Ultrasound": (
        "I65.21", "I65.22", "I65.23", "I65.29", "G45.9", "G45.3", "Z86.73", "R55", "R20.0", "R20.2",
        "R29.810", "R47.01", "R51.9", "R53.1", "H93.A9", "I10", "E78.5", "I25.10", "Z82.3",
    ),
    "Chest / Thorax Ultrasound": (
        "R07.1", "R07.81", "R07.89", "R06.00", "R06.02", "R05.9", "R09.1", "R91.1", "R91.8",
        "J93.9", "J98.6", "M94.0", "D17.1", "S20.219A", "S29.9XXA", "R93.89",
    ),
    "Echocardiogram (Heart Ultrasound)": (
        "R07.89", "R06.00", "R00.0", "R00.1", "R00.2", "R55", "R42", "R60.0", "R94.31", "R93.1",
        "I10", "I25.10", "I34.0", "I34.1", "I35.0", "I35.1", "I42.9", "I48.91", "I49.9", "I50.20",
        "I50.9", "I51.7", "I31.39", "I71.21", "I77.810", "Z01.810", "Z13.6", "Z82.49", "Z95.2",
    ),
    "FibroScan / Liver Elastography": (
        "K74.01", "K74.02", "K74.3", "K74.60", "K75.4", "K75.81", "K76.9", "K70.0", "K70.30",
        "B18.1", "B18.2", "R16.0", "R94.5", "R93.2", "D69.6", "E11.9", "E66.9", "E83.119", "Z13.89",
    ),
    "Follicle Monitoring Ultrasound": _FERTILITY,
    "Gallbladder Ultrasound": (
        "R10.10", "R10.13", "R10.9", "R11.2", "R74.01", "R93.2", "K80.50", "K81.1", "K81.9",
        "K82.4", "K82.8", "K82.9", "K83.8", "Z87.19",
    ),
    "Hernia Ultrasound": (
        "R19.00", "R19.03", "R19.04", "R19.05", "R19.06", "R10.31", "R10.32", "R10.33", "R10.9",
        "R22.2", "R59.0", "K40.20", "K40.90", "K41.90", "K42.9", "K43.2", "K43.9", "K46.9",
    ),
    "IVF Follow-Up Ultrasound": _FERTILITY,
    "IVF Monitoring Package": _FERTILITY,
    "Kidney & Bladder Ultrasound": (
        "R10.A0", "R10.A1", "R10.A2", "R10.A3", "N20.1", "N20.9", "N23", "Z87.442", "R31.0",
        "R31.29", "R31.9", "R30.0", "R32", "R33.9", "R35.0", "R35.1", "R39.15", "N32.81", "N39.3",
        "N39.46", "N13.30", "N18.9", "N28.1", "N28.89", "N40.1", "R94.4", "R93.421", "R93.422",
        "R93.429", "I10",
    ),
    "Kidney Artery Doppler Ultrasound": (
        "I15.0", "I1A.0", "I16.0", "I77.3", "I72.2", "N28.0", "N18.9", "N26.1", "N27.0", "R80.9",
        "R09.89", "R93.429",
    ),
    "Kidney Ultrasound (Kidney Only)": (
        "R10.A0", "R10.A1", "R10.A2", "R10.A3", "N20.0", "N23", "Z87.442", "R31.9", "R80.9",
        "N13.30", "N18.9", "N28.1", "N28.89", "N39.0", "Q61.3", "Z90.5", "R93.421", "R93.422",
        "R93.429",
    ),
    "Leg  Artery Ultrasound": (
        "I70.211", "I70.212", "I70.213", "I70.219", "M79.604", "M79.605", "M79.606", "M79.661",
        "M79.662", "R20.0", "R20.2", "R60.0", "R09.89", "I73.00", "I74.3", "I72.4", "E11.51",
        "L97.909", "Z95.828",
    ),
    "Leg Vein Doppler Ultrasound": (
        "M79.606", "M79.661", "M79.662", "M79.89", "I83.90", "I83.91", "I83.92", "I83.811",
        "I83.812", "I83.813", "I87.2", "I87.009", "I82.401", "I82.402", "I82.409", "I80.01",
        "I80.02", "L03.115", "L03.116", "L53.9", "Z86.718",
    ),
    "Liver Ultrasound": (
        "R10.11", "R16.0", "R17", "R74.8", "R93.2", "K74.00", "K74.60", "K75.81", "K76.9", "K70.0",
        "B18.1", "B18.2", "B18.9", "D18.03", "E83.119",
    ),
    "Neck Soft-Tissue Ultrasound": (
        "R22.0", "R59.1", "R59.9", "I88.9", "L72.0", "L72.9", "L03.221", "D17.0", "K11.20",
        "R13.10", "R49.0", "E04.1", "E04.2", "E04.9", "E21.3", "Z08", "Z85.819",
    ),
    "Pelvic Ultrasound (Transabdominal + Transvaginal)": _GYNECOLOGY,
    "Pelvic Ultrasound (Transabdominal)": (
        "R10.20", "R10.21", "R10.22", "R10.23", "R10.24", "R10.31", "R10.32", "N94.6", "N92.0",
        "N92.1", "N93.9", "N95.0", "N91.2", "N83.201", "N83.202", "N83.209", "E28.2", "N80.9",
        "R19.00", "N40.0", "N40.1", "R33.9", "R35.0", "R39.9", "N39.0",
    ),
    "Soft Tissue Ultrasound": (
        "R22.0", "R22.2", "R22.30", "R22.31", "R22.32", "R22.33", "R22.40", "R22.41", "R22.42",
        "R22.43", "M25.511", "M25.512", "M75.101", "M75.102", "M76.60", "M77.9", "M72.20", "M67.40",
        "M71.20", "M79.81", "M79.89", "L72.0", "L03.90",
    ),
    "Spleen Ultrasound": (
        "R10.9", "R16.2", "R93.5", "D73.1", "D73.4", "D73.5", "D73.89", "D69.6", "D64.9", "D72.819",
        "D72.829", "K76.6", "B27.90",
    ),
    "Testicular / Scrotal Ultrasound": (
        "N50.811", "N50.812", "N50.82", "N50.3", "N43.3", "N43.40", "I86.1", "N44.00", "N44.2",
        "N45.1", "N45.2", "N45.3", "N46.9", "N53.19", "Q53.9", "R36.1", "K40.90", "S39.94XA",
        "S30.22XA", "R93.811", "R93.812", "R93.813", "R93.819", "Z31.41",
    ),
    "Thyroid Ultrasound": (
        "E04.2", "E03.9", "E05.90", "E06.3", "E06.9", "E07.9", "D34", "E21.3", "E89.0", "R22.1",
        "R59.0", "R13.10", "R49.0", "M54.2", "Z80.8", "Z85.850",
    ),
}  # fmt: skip


_LISTS: dict[str, tuple[str, ...]] = {
    match_key(exam): tuple(
        dict.fromkeys(
            [code for codes in reasons.values() for code in codes] + list(EXAM_SHORTLISTS[exam])
        )
    )
    for exam, reasons in EXAM_REASON_CODES.items()
}
_MAPPED: dict[str, dict[str, tuple[str, ...]]] = {
    match_key(exam): {match_key(reason): codes for reason, codes in reasons.items()}
    for exam, reasons in EXAM_REASON_CODES.items()
}

MAX_MATCHES = 6

# What patients write -> words used in the official descriptions.
_ALIASES: tuple[tuple[str, str], ...] = (
    (r"gas|gassy", "gaseous flatulence"),
    (r"bloat\w*", "distension"),
    (r"indigestion|digestive|digestion", "dyspepsia"),
    (r"lfts?|liver enzymes?|liver function", "liver transaminase function"),
    (r"bilirubin|yellow\w*", "jaundice"),
    (r"kidney stones?|renal stones?", "calculus kidney"),
    (r"gall ?stones?", "calculus gallbladder"),
    (r"renal", "kidney"),
    (r"early pregnancy", "supervision normal pregnancy first trimester"),
    (r"fibroids?", "leiomyoma"),
    (r"steatosis|staetosis", "fatty liver"),
    (r"hashimoto\w*", "autoimmune thyroiditis"),
    (r"bumps?|mass|knot", "lump"),
    (r"swollen|puffy|swelling", "swelling edema"),
    (r"sob|short of breath", "shortness breath dyspnea"),
    (r"plaque", "atherosclerosis occlusion"),
    (r"blood clots?|clots?|dvt", "thrombosis embolism"),
    (r"high blood pressure|hbp|high bp", "hypertension"),
    (r"painful periods?|cramps?|cramping", "dysmenorrhea"),
    (r"(?:heavy|continuous\w*) (?:bleeding|periods?)|bleeding continuously", "excessive bleeding"),
    (r"no period|missed periods?", "amenorrhea"),
    (r"periods?", "menstruation"),
    (r"ejaculat\w*", "ejaculatory"),
    (r"semen|sperm", "male infertility"),
    (r"blood in (?:the |my )?urine", "hematuria"),
    (r"frequent urination|urinat\w*", "micturition urination"),
    (r"low platelets?", "thrombocytopenia"),
    (r"ejection fraction", "heart failure cardiomyopathy"),
    (r"redness|red", "erythematous cellulitis"),
    (r"bulge", "hernia swelling"),
    (r"dizzy", "dizziness"),
    (r"numb\w*|tingling", "paresthesia anesthesia"),
    (r"ct|mri|x ?ray|scan", "imaging"),
    (r"under (?:the |my |her |his )?ribs?|rib ?cage", "upper quadrant"),
    (r"rlq", "right lower quadrant"),
    (r"llq", "left lower quadrant"),
    (r"ruq", "right upper quadrant"),
    (r"luq", "left upper quadrant"),
    (r"routine|check ?up|yearly|annual\w*", "screening"),
    (r"enlarged thyroid", "goiter"),
)
_ALIAS_PATTERNS = tuple((re.compile(rf"\b(?:{p})\b"), words) for p, words in _ALIASES)

# Outpatient coding rules: an unconfirmed diagnosis is not coded, the symptom
# is. With these words only symptom (R) and encounter (Z) codes are matched.
_UNCONFIRMED = re.compile(
    r"\b(?:rule ?out|r o|suspect\w*|possib\w*|potential\w*|probabl\w*|likely|maybe|"
    r"check\w* for|look\w* for)\b"
)

_SIDE_WORDS = frozenset({"right", "left", "bilateral", "upper", "lower"})
# Too general to make a match alone: "heart palpitations" is not heart failure.
_WEAK_WORDS = _SIDE_WORDS | {
    "abnormal", "disease", "disorder", "enlarged", "finding", "function", "heart", "imaging",
    "kidney", "leg", "liver", "pregnancy", "renal", "thyroid", "uterus",
}  # fmt: skip

# Personal and family history codes need the patient to say so.
_HISTORY_CODES = ("Z8", "Z9")
_HISTORY = re.compile(r"\b(?:history|hx|had|previous\w*|past|ago|family|removed|surgery)\b")
_STOP_WORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "by", "for", "from", "had", "has", "have", "her",
        "his", "if", "in", "is", "it", "its", "my", "no", "not", "of", "on", "or", "other",
        "our", "she", "he", "the", "their", "this", "to", "up", "was", "we", "with", "without",
        "you", "elsewhere", "classified", "encounter", "initial", "specified", "unspecified",
        "site", "side", "type", "due", "after",
    }
)  # fmt: skip


@dataclass(frozen=True)
class Icd10Option:
    code: str
    description: str
    suggested: bool  # fits the patient's reason; listed first


@dataclass(frozen=True)
class Icd10Options:
    options: list[Icd10Option]
    message: str | None


def _words(value: str) -> set[str]:
    words = set()
    for word in match_key(value).split():
        if len(word) < 2 or word in _STOP_WORDS:
            continue
        words.add(word[:-1] if len(word) > 3 and word[-1] == "s" and word[-2] != "s" else word)
    return words


_DESCRIPTION_WORDS = {code: _words(text) for code, text in ICD10_DESCRIPTIONS.items()}


def _matches(text: str, codes: tuple[str, ...], *, unconfirmed: bool) -> list[str]:
    """Codes whose description shares words with the patient's text, best
    first. A word found in few of the exam's descriptions counts for more."""
    normalized = match_key(text)
    extra = [words for pattern, words in _ALIAS_PATTERNS if pattern.search(normalized)]
    wanted = _words(" ".join([normalized, *extra]))
    frequency = Counter(word for code in codes for word in _DESCRIPTION_WORDS[code])

    history = bool(_HISTORY.search(normalized))

    scored: list[tuple[float, int, str]] = []
    for position, code in enumerate(codes):
        if unconfirmed and code[0] not in "RZ":
            continue
        if code.startswith(_HISTORY_CODES) and not history:
            continue
        shared = wanted & _DESCRIPTION_WORDS[code]
        if shared - _WEAK_WORDS or len(shared - _SIDE_WORDS) >= 2:
            score = sum(1 / frequency[word] for word in shared)
            scored.append((score, position, code))

    # Only matches close to the best one: a weak match is worse than none.
    best = max((score for score, _, _ in scored), default=0.0)
    scored = [item for item in scored if item[0] >= best / 2]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [code for _, _, code in scored[:MAX_MATCHES]]


def find_icd10_options(
    exam_type: str | None, reason: str | None, reason_other: str | None
) -> Icd10Options:
    """The exam's short list, with the codes that fit the reason first."""
    exam = clean_text(exam_type)
    codes = _LISTS.get(match_key(exam))

    if codes is None:
        return Icd10Options(
            options=[],
            message=(
                f'No ICD-10 list is set up for the exam "{exam or "unknown"}". '
                "Enter the codes and diagnosis manually."
            ),
        )

    chosen = match_key(clean_text(reason))
    message = None
    suggested = list(_MAPPED[match_key(exam)].get(chosen, ()))

    if not suggested:
        # "Other" itself says nothing; the patient's words are in reason_other.
        picked = "" if chosen.split()[:1] == ["other"] else chosen
        text = f"{picked} {clean_text(reason_other)}".strip()
        unconfirmed = bool(_UNCONFIRMED.search(match_key(text)))
        suggested = _matches(text, codes, unconfirmed=unconfirmed)
        if unconfirmed:
            message = (
                "The patient describes something not yet confirmed. Pick the symptom or reason "
                "for the exam, not the suspected diagnosis."
            )

    ordered = list(dict.fromkeys([*suggested, *codes]))
    return Icd10Options(
        options=[
            Icd10Option(code, ICD10_DESCRIPTIONS[code], code in suggested) for code in ordered
        ],
        message=message,
    )
