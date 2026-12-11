"""ICD-10 suggestions for the superbill, from the patient's intake reason.

The patient picks a "Reason for the appointment" on the exam's Acuity intake
form (stored in patients.reason, free text in patients.reason_other). Each
exam's options map to ICD-10 codes per the "ScanX ICD-10 Codes - Reason
Options" sheet. Reasons with no codes ("Other", "Doctor referral", ...) leave
the fields blank for staff to fill in.

To change a mapping, edit EXAM_REASON_CODES (and ICD10_DESCRIPTIONS for a new
code). Exam types are Acuity's appointment type names; exam and reason are
matched ignoring case, punctuation and spacing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape

ICD10_DESCRIPTIONS: dict[str, str] = {
    "B18.9": "Chronic viral hepatitis, unspecified",
    "D17.9": "Benign lipomatous neoplasm, unspecified",
    "D25.9": "Leiomyoma of uterus, unspecified",
    "D75.9": "Disease of blood and blood-forming organs, unspecified",
    "E04.1": "Nontoxic single thyroid nodule",
    "E04.9": "Nontoxic goiter, unspecified",
    "E28.2": "Polycystic ovarian syndrome",
    "E34.9": "Endocrine disorder, unspecified",
    "I10": "Essential (primary) hypertension",
    "I70.1": "Atherosclerosis of renal artery",
    "I73.9": "Peripheral vascular disease, unspecified",
    "I83.93": "Asymptomatic varicose veins of bilateral lower extremities",
    "I99.9": "Unspecified disorder of circulatory system",
    "J90": "Pleural effusion, not elsewhere classified",
    "K30": "Functional dyspepsia",
    "K74.00": "Hepatic fibrosis, unspecified",
    "K76.0": "Fatty (change of) liver, not elsewhere classified",
    "K76.6": "Portal hypertension",
    "K76.89": "Other specified diseases of liver",
    "K76.9": "Liver disease, unspecified",
    "K80.20": "Calculus of gallbladder without cholecystitis without obstruction",
    "K82.9": "Disease of gallbladder, unspecified",
    "L02.11": "Cutaneous abscess of neck",
    "L02.212": "Cutaneous abscess of back [any part, except buttock and flank]",
    "L02.91": "Cutaneous abscess, unspecified",
    "L53.9": "Erythematous condition, unspecified",
    "L72.9": "Follicular cyst of the skin and subcutaneous tissue, unspecified",
    "M25.519": "Pain in unspecified shoulder",
    "M54.2": "Cervicalgia",
    "M54.9": "Dorsalgia, unspecified",
    "M62.89": "Other specified disorders of muscle",
    "M75.100": (
        "Unspecified rotator cuff tear or rupture of unspecified shoulder, "
        "not specified as traumatic"
    ),
    "M79.18": "Myalgia, other site",
    "M79.604": "Pain in right leg",
    "M79.605": "Pain in left leg",
    "N20.0": "Calculus of kidney",
    "N39.0": "Urinary tract infection, site not specified",
    "N42.9": "Disorder of prostate, unspecified",
    "N50.819": "Testicular pain, unspecified",
    "N50.89": "Other specified disorders of the male genital organs",
    "N83.209": "Unspecified ovarian cyst, unspecified side",
    "N85.9": "Noninflammatory disorder of uterus, unspecified",
    "N92.6": "Irregular menstruation, unspecified",
    "N93.9": "Abnormal uterine and vaginal bleeding, unspecified",
    "N97.9": "Female infertility, unspecified",
    "R01.1": "Cardiac murmur, unspecified",
    "R06.02": "Shortness of breath",
    "R07.9": "Chest pain, unspecified",
    "R09.89": (
        "Other specified symptoms and signs involving the circulatory and respiratory systems"
    ),
    "R10.11": "Right upper quadrant pain",
    "R10.12": "Left upper quadrant pain",
    "R10.2": "Pelvic and perineal pain",
    "R10.30": "Lower abdominal pain, unspecified",
    "R10.9": "Unspecified abdominal pain",
    "R11.0": "Nausea",
    "R14.0": "Abdominal distension (gaseous)",
    "R16.1": "Splenomegaly, not elsewhere classified",
    "R17": "Unspecified jaundice",
    "R19.09": "Other intra-abdominal and pelvic swelling, mass and lump",
    "R22.1": "Localized swelling, mass and lump, neck",
    "R22.2": "Localized swelling, mass and lump, trunk",
    "R22.30": "Localized swelling, mass and lump, unspecified upper limb",
    "R22.9": "Localized swelling, mass and lump, unspecified",
    "R39.9": "Unspecified symptoms and signs involving the genitourinary system",
    "R42": "Dizziness and giddiness",
    "R52": "Pain, unspecified",
    "R59.0": "Localized enlarged lymph nodes",
    "R60.0": "Localized edema",
    "R74.01": "Elevation of levels of liver transaminase levels",
    "R94.4": "Abnormal results of kidney function studies",
    "R94.5": "Abnormal results of liver function studies",
    "R94.6": "Abnormal results of thyroid function studies",
    "S19.9XXA": "Unspecified injury of neck, initial encounter",
    "S39.91XA": "Unspecified injury of abdomen, initial encounter",
    "T14.8XXA": "Other injury of unspecified body region, initial encounter",
    "T14.90XA": "Injury, unspecified, initial encounter",
    "Z09": (
        "Encounter for follow-up examination after completed treatment for conditions "
        "other than malignant neoplasm"
    ),
    "Z13.6": "Encounter for screening for cardiovascular disorders",
    "Z13.89": "Encounter for screening for other disorder",
    "Z31.41": "Encounter for fertility testing",
    "Z31.83": "Encounter for assisted reproductive fertility procedure cycle",
    "Z31.9": "Encounter for procreative management, unspecified",
    "Z34.91": "Encounter for supervision of normal pregnancy, unspecified, first trimester",
    "Z84.89": "Family history of other specified conditions",
    "Z86.19": "Personal history of other infectious and parasitic diseases",
    "Z87.440": "Personal history of urinary (tract) infections",
    "Z87.891": "Personal history of nicotine dependence",
    "Z90.49": "Acquired absence of other specified parts of digestive tract",
    "Z98.890": "Other specified postprocedural states",
}

_FERTILITY_REASONS: dict[str, tuple[str, ...]] = {
    "Baseline Ultrasound for TIC/IUI/IVF/ET Cycle": ("Z31.83",),
    "Follicular Monitoring": ("Z31.83",),
    "Endometrial Lining Check": ("Z31.83",),
    "Ovulation Confirmation": ("Z31.41",),
    "Other Fertility Monitoring Reason": ("Z31.9",),
}

# Acuity appointment type -> intake reason option -> ICD-10 codes, in the
# order they are printed. An empty tuple means "no code; staff enter it".
EXAM_REASON_CODES: dict[str, dict[str, tuple[str, ...]]] = {
    "Transvaginal Ultrasound": {
        "Pelvic pain": ("R10.2",),
        "Ovarian cysts": ("N83.209",),
        "Irregular bleeding": ("N93.9",),
        "PCOS": ("E28.2",),
        "Other": (),
    },
    "Abdominal Arteries & Veins Ultrasound": {
        "Full abdominal vascular assessment": ("Z13.6",),
        "Liver/kidney circulation concerns": ("I99.9",),
        "Other": (),
    },
    "Abdominal Ultrasound (Complete)": {
        "Abdominal pain": ("R10.9",),
        "Liver/gallbladder issues": ("K76.9", "K82.9"),
        "Bloating": ("R14.0",),
        "Jaundice": ("R17",),
        "Elevated liver enzymes": ("R74.01",),
        "Routine check / preventive screening": ("Z13.89",),
        "Other": (),
    },
    "Abdominal Veins Ultrasound": {
        "Liver disease": ("K76.9",),
        "Portal hypertension": ("K76.6",),
        "Abnormal liver function tests": ("R94.5",),
        "Other": (),
    },
    "Aorta / AAA Screening Ultrasound": {
        "Routine vascular screening": ("Z13.6",),
        "Family history of aneurysm": ("Z13.6", "Z84.89"),
        "Smoking history": ("Z87.891", "Z13.6"),
        "Other": (),
    },
    "Axilla (Underarm) Ultrasound": {
        "Swelling or lump under arm": ("R22.30",),
        "Lymph node check": ("R59.0",),
        "Other": (),
    },
    "Back Soft-Tissue Ultrasound": {
        "Lump or pain in back": ("R22.2", "M54.9"),
        "Abscess or cyst evaluation": ("L02.212", "L72.9"),
        "Other": (),
    },
    "Baseline AFC Ultrasound": _FERTILITY_REASONS,
    "Buttock Soft-Tissue Ultrasound": {
        # One option in Acuity; the sheet split it at its commas.
        "Pain, swelling, or lump in buttock area": ("M79.18", "R22.2"),
        "Other": (),
    },
    "Carotid Artery Ultrasound": {
        "Dizziness": ("R42",),
        "Stroke risk": ("Z13.6",),
        "Carotid bruit": ("R09.89",),
        "Post-surgery follow-up": ("Z09", "Z98.890"),
        "Other": (),
    },
    "Chest / Thorax Ultrasound": {
        "Chest pain": ("R07.9",),
        "Fluid in lungs": ("J90",),
        "Mass check": ("R22.2",),
        "Other": (),
    },
    "Echocardiogram (Heart Ultrasound)": {
        "Chest pain": ("R07.9",),
        "Shortness of breath": ("R06.02",),
        "Heart murmur": ("R01.1",),
        "Cardiac follow-up": ("Z09",),
        "Other": (),
    },
    "FibroScan / Liver Elastography": {
        "Abnormal liver enzymes": ("R74.01",),
        "Fatty liver": ("K76.0",),
        "Fibrosis monitoring": ("K74.00",),
        "Hepatitis follow-up": ("B18.9",),
        "Other": (),
    },
    "Follicle Monitoring Ultrasound": _FERTILITY_REASONS,
    "Gallbladder Ultrasound": {
        "Right upper abdominal pain": ("R10.11",),
        "Gallstones": ("K80.20",),
        "Indigestion or bloating after meals": ("K30", "R14.0"),
        "Jaundice or yellowing of eyes/skin": ("R17",),
        "Nausea related to fatty foods": ("R11.0",),
        "Follow-up after gallbladder surgery": ("Z09", "Z90.49"),
        "Other": (),
    },
    "Hernia Ultrasound": {
        "Groin or abdominal bulge": ("R19.09",),
        "Post-surgery check": ("Z09", "Z98.890"),
        "Pain with lifting": ("R10.30",),
    },
    "IVF Follow-Up Ultrasound": _FERTILITY_REASONS,
    "IVF Monitoring Package": _FERTILITY_REASONS,
    "Kidney & Bladder Ultrasound": {
        "Urinary issues": ("R39.9",),
        "Flank pain": ("R10.9",),
        "Kidney stones": ("N20.0",),
        "Recurrent UTIs": ("N39.0", "Z87.440"),
        "Other": (),
    },
    "Kidney Artery Doppler Ultrasound": {
        "High blood pressure": ("I10",),
        "Kidney function concerns": ("R94.4",),
        "Renal artery stenosis": ("I70.1",),
        "Other": (),
    },
    "Kidney Ultrasound (Kidney Only)": {
        "High blood pressure": ("I10",),
        "Kidney function concerns": ("R94.4",),
        "Renal artery stenosis": ("I70.1",),
        "Other": (),
    },
    "Leg  Artery Ultrasound": {
        "Leg pain with walking": ("I73.9",),
        "Poor circulation": ("I73.9",),
        "Peripheral artery disease": ("I73.9",),
        "Other": (),
    },
    "Leg Vein Doppler Ultrasound": {
        "Leg swelling": ("R60.0",),
        "Varicose veins": ("I83.93",),
        "Suspected DVT": ("M79.604", "M79.605", "R60.0"),
        "Other": (),
    },
    "Liver Ultrasound": {
        "Elevated liver enzymes": ("R74.01",),
        "Fatty liver  Liver cysts or lesions": ("K76.0", "K76.89"),
        "Abnormal liver function tests (LFTs)": ("R94.5",),
        "Routine liver screening": ("Z13.89",),
        "Follow-up after hepatitis treatment": ("Z09", "Z86.19"),
        "Other": (),
    },
    "Neck Soft-Tissue Ultrasound": {
        "Lump in the neck": ("R22.1",),
        "Swollen gland": ("R59.0",),
        "Neck swelling": ("R22.1",),
        "Painful lump in the neck": ("R22.1",),
        "Soft-tissue mass in the neck": ("R22.1",),
        "Neck cyst": ("R22.1",),
        "Enlarged lymph node": ("R59.0",),
        "Infection or abscess check": ("L02.11",),
        "Redness or tenderness in the neck": ("L53.9", "M54.2"),
        "Follow-up on neck lump": ("R22.1",),
        "Post-surgery neck evaluation": ("Z09", "Z98.890"),
        "Neck trauma or injury swelling": ("S19.9XXA",),
        "Provider recommended this exam": (),
        "Other": (),
    },
    "Pelvic Ultrasound (Transabdominal + Transvaginal)": {
        "Pelvic pain": ("R10.2",),
        "Irregular menstrual bleeding": ("N92.6",),
        "Ovarian cyst evaluation": ("N83.209",),
        "Fibroid evaluation": ("D25.9",),
        "PCOS evaluation": ("E28.2",),
        "Infertility assessment": ("N97.9",),
        "Endometrial lining evaluation": ("N85.9",),
        "Early pregnancy evaluation": ("Z34.91",),
        "Follow-up imaging": (),
        "Hormonal imbalance": ("E34.9",),
        "Doctor referral": (),
        "Other (free text)": (),
    },
    "Pelvic Ultrasound (Transabdominal)": {
        "Pelvic pain": ("R10.2",),
        "Irregular periods": ("N92.6",),
        "Fibroids": ("D25.9",),
        "Infertility": ("N97.9",),
        "Prostate issues": ("N42.9",),
        "Other": (),
    },
    "Soft Tissue Ultrasound": {
        "Suspected muscle tear": ("M62.89",),
        "Rotator cuff injury": ("M75.100",),
        "Shoulder pain": ("M25.519",),
        "Sports injury": ("T14.90XA",),
        "Tendon injury": ("T14.8XXA",),
        "Swelling after injury": ("R22.9", "T14.90XA"),
        "Lump under the skin": ("R22.9",),
        "Mass or bump on body": ("R22.9",),
        "Soft tissue swelling": ("R22.9",),
        "Cyst evaluation": ("L72.9",),
        "Lipoma (fatty lump)": ("D17.9",),
        "Abscess or infection": ("L02.91",),
        "Painful mass": ("R22.9",),
        "Localized pain": ("R52",),
        "Follow-up imaging": (),
        "Doctor referral": (),
        "Other": (),
    },
    "Spleen Ultrasound": {
        "Left upper abdominal pain": ("R10.12",),
        "Enlarged spleen": ("R16.1",),
        # One option in Acuity; the sheet split it at its comma.
        "Follow-up after infection (e.g., mono)": ("Z09", "Z86.19"),
        "Abnormal blood counts": ("D75.9",),
        "Trauma or injury to abdomen": ("S39.91XA",),
        "Evaluation of splenomegaly": ("R16.1",),
    },
    "Testicular / Scrotal Ultrasound": {
        "Testicular pain": ("N50.819",),
        "Swelling": ("N50.89",),
        "Lump evaluation": ("N50.89",),
        "Other": (),
    },
    "Thyroid Ultrasound": {
        "Thyroid nodule": ("E04.1",),
        "Goiter": ("E04.9",),
        "Abnormal thyroid labs": ("R94.6",),
        "Other": (),
    },
}

_REASON_OTHER_MAX = 150


def _key(value: str) -> str:
    """Case, punctuation and spacing do not count when matching."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.lower()).split())


_BY_EXAM: dict[str, dict[str, tuple[str, ...]]] = {
    _key(exam): {_key(reason): codes for reason, codes in reasons.items()}
    for exam, reasons in EXAM_REASON_CODES.items()
}


@dataclass(frozen=True)
class Icd10Suggestion:
    codes: str  # "K30, R14.0", or "" for staff to fill in
    description: str  # "Functional dyspepsia; Abdominal distension (gaseous)"
    warning: str


def _clean(value: str | None) -> str:
    return " ".join(unescape(value or "").split())


def suggest_icd10(
    exam_type: str | None, reason: str | None, reason_other: str | None
) -> Icd10Suggestion:
    """ICD-10 codes and diagnosis description for the patient's intake
    reason, with a warning that tells staff what to check or fill in."""
    exam = _clean(exam_type)
    chosen = _clean(reason)
    manual = "Enter the ICD-10 codes and diagnosis manually."

    if not chosen:
        return Icd10Suggestion("", "", f"No reason for the exam is on file. {manual}")

    # Matched on exam and reason together: the same reason can mean different
    # codes on different exams, so an unknown exam is never guessed.
    exam_reasons = _BY_EXAM.get(_key(exam))
    if exam_reasons is None:
        return Icd10Suggestion(
            "", "", f'No ICD-10 codes are set up for the exam "{exam or "unknown"}". {manual}'
        )

    codes = exam_reasons.get(_key(chosen))
    if codes is None:
        return Icd10Suggestion(
            "", "", f'No ICD-10 code is set up for the reason "{chosen}" on "{exam}". {manual}'
        )

    if not codes:
        other = _clean(reason_other)
        if len(other) > _REASON_OTHER_MAX:
            other = other[: _REASON_OTHER_MAX - 1].rstrip() + "…"
        detail = f' ("{other}")' if other else ""
        return Icd10Suggestion(
            "", "", f'The patient\'s reason for the exam is "{chosen}"{detail}. {manual}'
        )

    return Icd10Suggestion(
        codes=", ".join(codes),
        description="; ".join(ICD10_DESCRIPTIONS[code] for code in codes),
        warning=(
            f'The ICD-10 codes are suggested from the patient\'s reason for the exam ("{chosen}"). '
            "Confirm them."
        ),
    )
