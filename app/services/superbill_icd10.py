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

# Official ICD-10-CM FY2027 wording. Every code must be billable (the most
# specific level): codes are split or retired each October 1.
ICD10_DESCRIPTIONS: dict[str, str] = {
    "B18.1": "Chronic viral hepatitis B without delta-agent",
    "B18.2": "Chronic viral hepatitis C",
    "B18.9": "Chronic viral hepatitis, unspecified",
    "B27.90": "Infectious mononucleosis, unspecified without complication",
    "D17.0": "Benign lipomatous neoplasm of skin and subcutaneous tissue of head, face and neck",
    "D17.1": "Benign lipomatous neoplasm of skin and subcutaneous tissue of trunk",
    "D17.21": "Benign lipomatous neoplasm of skin and subcutaneous tissue of right arm",
    "D17.22": "Benign lipomatous neoplasm of skin and subcutaneous tissue of left arm",
    "D17.9": "Benign lipomatous neoplasm, unspecified",
    "D18.03": "Hemangioma of intra-abdominal structures",
    "D25.9": "Leiomyoma of uterus, unspecified",
    "D34": "Benign neoplasm of thyroid gland",
    "D64.9": "Anemia, unspecified",
    "D69.6": "Thrombocytopenia, unspecified",
    "D72.819": "Decreased white blood cell count, unspecified",
    "D72.829": "Elevated white blood cell count, unspecified",
    "D73.1": "Hypersplenism",
    "D73.4": "Cyst of spleen",
    "D73.5": "Infarction of spleen",
    "D73.89": "Other diseases of spleen",
    "D75.9": "Disease of blood and blood-forming organs, unspecified",
    "E03.9": "Hypothyroidism, unspecified",
    "E04.1": "Nontoxic single thyroid nodule",
    "E04.2": "Nontoxic multinodular goiter",
    "E04.9": "Nontoxic goiter, unspecified",
    "E05.90": "Thyrotoxicosis, unspecified without thyrotoxic crisis or storm",
    "E06.3": "Autoimmune thyroiditis",
    "E06.9": "Thyroiditis, unspecified",
    "E07.9": "Disorder of thyroid, unspecified",
    "E11.51": "Type 2 diabetes mellitus with diabetic peripheral angiopathy without gangrene",
    "E11.9": "Type 2 diabetes mellitus without complications",
    "E21.3": "Hyperparathyroidism, unspecified",
    "E28.2": "Polycystic ovarian syndrome",
    "E28.39": "Other primary ovarian failure",
    "E34.9": "Endocrine disorder, unspecified",
    "E66.9": "Obesity, unspecified",
    "E78.5": "Hyperlipidemia, unspecified",
    "E83.119": "Hemochromatosis, unspecified",
    "E89.0": "Postprocedural hypothyroidism",
    "F17.210": "Nicotine dependence, cigarettes, uncomplicated",
    "G45.3": "Amaurosis fugax",
    "G45.9": "Transient cerebral ischemic attack, unspecified",
    "H93.A9": "Pulsatile tinnitus, unspecified ear",
    "I10": "Essential (primary) hypertension",
    "I15.0": "Renovascular hypertension",
    "I16.0": "Hypertensive urgency",
    "I1A.0": "Resistant hypertension",
    "I25.10": "Atherosclerotic heart disease of native coronary artery without angina pectoris",
    "I31.39": "Other pericardial effusion (noninflammatory)",
    "I34.0": "Nonrheumatic mitral (valve) insufficiency",
    "I34.1": "Nonrheumatic mitral (valve) prolapse",
    "I35.0": "Nonrheumatic aortic (valve) stenosis",
    "I35.1": "Nonrheumatic aortic (valve) insufficiency",
    "I42.9": "Cardiomyopathy, unspecified",
    "I48.91": "Unspecified atrial fibrillation",
    "I49.9": "Cardiac arrhythmia, unspecified",
    "I50.20": "Unspecified systolic (congestive) heart failure",
    "I50.9": "Heart failure, unspecified",
    "I51.7": "Cardiomegaly",
    "I65.21": "Occlusion and stenosis of right carotid artery",
    "I65.22": "Occlusion and stenosis of left carotid artery",
    "I65.23": "Occlusion and stenosis of bilateral carotid arteries",
    "I65.29": "Occlusion and stenosis of unspecified carotid artery",
    "I70.0": "Atherosclerosis of aorta",
    "I70.1": "Atherosclerosis of renal artery",
    "I70.211": (
        "Atherosclerosis of native arteries of extremities with intermittent "
        "claudication, right leg"
    ),
    "I70.212": (
        "Atherosclerosis of native arteries of extremities with intermittent claudication, left leg"
    ),
    "I70.213": (
        "Atherosclerosis of native arteries of extremities with intermittent "
        "claudication, bilateral legs"
    ),
    "I70.219": (
        "Atherosclerosis of native arteries of extremities with intermittent "
        "claudication, unspecified extremity"
    ),
    "I71.21": "Aneurysm of the ascending aorta, without rupture",
    "I71.40": "Abdominal aortic aneurysm, without rupture, unspecified",
    "I71.41": "Pararenal abdominal aortic aneurysm, without rupture",
    "I71.42": "Juxtarenal abdominal aortic aneurysm, without rupture",
    "I71.43": "Infrarenal abdominal aortic aneurysm, without rupture",
    "I72.2": "Aneurysm of renal artery",
    "I72.4": "Aneurysm of artery of lower extremity",
    "I72.8": "Aneurysm of other specified arteries",
    "I73.00": "Raynaud's syndrome without gangrene",
    "I73.9": "Peripheral vascular disease, unspecified",
    "I74.3": "Embolism and thrombosis of arteries of the lower extremities",
    "I77.3": "Arterial fibromuscular dysplasia",
    "I77.4": "Celiac artery compression syndrome",
    "I77.810": "Thoracic aortic ectasia",
    "I77.811": "Abdominal aortic ectasia",
    "I80.01": "Phlebitis and thrombophlebitis of superficial vessels of right lower extremity",
    "I80.02": "Phlebitis and thrombophlebitis of superficial vessels of left lower extremity",
    "I81": "Portal vein thrombosis",
    "I82.0": "Budd-Chiari syndrome",
    "I82.401": "Acute embolism and thrombosis of unspecified deep veins of right lower extremity",
    "I82.402": "Acute embolism and thrombosis of unspecified deep veins of left lower extremity",
    "I82.409": (
        "Acute embolism and thrombosis of unspecified deep veins of unspecified lower extremity"
    ),
    "I83.811": "Varicose veins of right lower extremity with pain",
    "I83.812": "Varicose veins of left lower extremity with pain",
    "I83.813": "Varicose veins of bilateral lower extremities with pain",
    "I83.90": "Asymptomatic varicose veins of unspecified lower extremity",
    "I83.91": "Asymptomatic varicose veins of right lower extremity",
    "I83.92": "Asymptomatic varicose veins of left lower extremity",
    "I83.93": "Asymptomatic varicose veins of bilateral lower extremities",
    "I85.00": "Esophageal varices without bleeding",
    "I86.1": "Scrotal varices",
    "I87.009": "Postthrombotic syndrome without complications of unspecified extremity",
    "I87.2": "Venous insufficiency (chronic) (peripheral)",
    "I88.9": "Nonspecific lymphadenitis, unspecified",
    "I99.9": "Unspecified disorder of circulatory system",
    "J90": "Pleural effusion, not elsewhere classified",
    "J93.9": "Pneumothorax, unspecified",
    "J98.6": "Disorders of diaphragm",
    "K11.20": "Sialoadenitis, unspecified",
    "K30": "Functional dyspepsia",
    "K40.20": (
        "Bilateral inguinal hernia, without obstruction or gangrene, not specified as recurrent"
    ),
    "K40.90": (
        "Unilateral inguinal hernia, without obstruction or gangrene, not specified as recurrent"
    ),
    "K41.90": (
        "Unilateral femoral hernia, without obstruction or gangrene, not specified as recurrent"
    ),
    "K42.9": "Umbilical hernia without obstruction or gangrene",
    "K43.2": "Incisional hernia without obstruction or gangrene",
    "K43.9": "Ventral hernia without obstruction or gangrene",
    "K46.9": "Unspecified abdominal hernia without obstruction or gangrene",
    "K55.1": "Chronic vascular disorders of intestine",
    "K70.0": "Alcoholic fatty liver",
    "K70.30": "Alcoholic cirrhosis of liver without ascites",
    "K74.00": "Hepatic fibrosis, unspecified",
    "K74.01": "Hepatic fibrosis, early fibrosis",
    "K74.02": "Hepatic fibrosis, advanced fibrosis",
    "K74.3": "Primary biliary cirrhosis",
    "K74.60": "Unspecified cirrhosis of liver",
    "K75.4": "Autoimmune hepatitis",
    "K75.81": "Nonalcoholic steatohepatitis (NASH)",
    "K76.0": "Fatty (change of) liver, not elsewhere classified",
    "K76.6": "Portal hypertension",
    "K76.89": "Other specified diseases of liver",
    "K76.9": "Liver disease, unspecified",
    "K80.20": "Calculus of gallbladder without cholecystitis without obstruction",
    "K80.50": "Calculus of bile duct without cholangitis or cholecystitis without obstruction",
    "K81.1": "Chronic cholecystitis",
    "K81.9": "Cholecystitis, unspecified",
    "K82.4": "Cholesterolosis of gallbladder",
    "K82.8": "Other specified diseases of gallbladder",
    "K82.9": "Disease of gallbladder, unspecified",
    "K83.8": "Other specified diseases of biliary tract",
    "L02.11": "Cutaneous abscess of neck",
    "L02.212": "Cutaneous abscess of back [any part, except buttock and flank]",
    "L02.31": "Cutaneous abscess of buttock",
    "L02.411": "Cutaneous abscess of right axilla",
    "L02.412": "Cutaneous abscess of left axilla",
    "L02.91": "Cutaneous abscess, unspecified",
    "L03.111": "Cellulitis of right axilla",
    "L03.112": "Cellulitis of left axilla",
    "L03.115": "Cellulitis of right lower limb",
    "L03.116": "Cellulitis of left lower limb",
    "L03.221": "Cellulitis of neck",
    "L03.312": "Cellulitis of back [any part except buttock and flank]",
    "L03.317": "Cellulitis of buttock",
    "L03.90": "Cellulitis, unspecified",
    "L05.01": "Pilonidal cyst with abscess",
    "L05.91": "Pilonidal cyst without abscess",
    "L53.9": "Erythematous condition, unspecified",
    "L72.0": "Epidermal cyst",
    "L72.3": "Sebaceous cyst",
    "L72.9": "Follicular cyst of the skin and subcutaneous tissue, unspecified",
    "L73.2": "Hidradenitis suppurativa",
    "L97.909": (
        "Non-pressure chronic ulcer of unspecified part of unspecified lower leg with "
        "unspecified severity"
    ),
    "M25.511": "Pain in right shoulder",
    "M25.512": "Pain in left shoulder",
    "M25.519": "Pain in unspecified shoulder",
    "M25.551": "Pain in right hip",
    "M25.552": "Pain in left hip",
    "M54.2": "Cervicalgia",
    "M54.30": "Sciatica, unspecified side",
    "M54.50": "Low back pain, unspecified",
    "M54.6": "Pain in thoracic spine",
    "M54.9": "Dorsalgia, unspecified",
    "M62.830": "Muscle spasm of back",
    "M62.89": "Other specified disorders of muscle",
    "M67.40": "Ganglion, unspecified site",
    "M71.20": "Synovial cyst of popliteal space [Baker], unspecified knee",
    "M72.20": "Plantar fascial fibromatosis, unspecified foot",
    "M75.100": (
        "Unspecified rotator cuff tear or rupture of unspecified shoulder, not specified "
        "as traumatic"
    ),
    "M75.101": (
        "Unspecified rotator cuff tear or rupture of right shoulder, not specified as traumatic"
    ),
    "M75.102": (
        "Unspecified rotator cuff tear or rupture of left shoulder, not specified as traumatic"
    ),
    "M76.60": "Achilles tendinitis, unspecified leg",
    "M77.9": "Enthesopathy, unspecified",
    "M79.18": "Myalgia, other site",
    "M79.604": "Pain in right leg",
    "M79.605": "Pain in left leg",
    "M79.606": "Pain in leg, unspecified",
    "M79.621": "Pain in right upper arm",
    "M79.622": "Pain in left upper arm",
    "M79.661": "Pain in right lower leg",
    "M79.662": "Pain in left lower leg",
    "M79.81": "Nontraumatic hematoma of soft tissue",
    "M79.89": "Other specified soft tissue disorders",
    "M94.0": "Chondrocostal junction syndrome [Tietze]",
    "N13.30": "Unspecified hydronephrosis",
    "N18.9": "Chronic kidney disease, unspecified",
    "N20.0": "Calculus of kidney",
    "N20.1": "Calculus of ureter",
    "N20.9": "Urinary calculus, unspecified",
    "N23": "Unspecified renal colic",
    "N26.1": "Atrophy of kidney (terminal)",
    "N27.0": "Small kidney, unilateral",
    "N28.0": "Ischemia and infarction of kidney",
    "N28.1": "Cyst of kidney, acquired",
    "N28.89": "Other specified disorders of kidney and ureter",
    "N32.81": "Overactive bladder",
    "N39.0": "Urinary tract infection, site not specified",
    "N39.3": "Stress incontinence (female) (male)",
    "N39.46": "Mixed incontinence",
    "N40.0": "Benign prostatic hyperplasia without lower urinary tract symptoms",
    "N40.1": "Benign prostatic hyperplasia with lower urinary tract symptoms",
    "N42.9": "Disorder of prostate, unspecified",
    "N43.3": "Hydrocele, unspecified",
    "N43.40": "Spermatocele of epididymis, unspecified",
    "N44.00": "Torsion of testis, unspecified",
    "N44.2": "Benign cyst of testis",
    "N45.1": "Epididymitis",
    "N45.2": "Orchitis",
    "N45.3": "Epididymo-orchitis",
    "N46.9": "Male infertility, unspecified",
    "N50.3": "Cyst of epididymis",
    "N50.811": "Right testicular pain",
    "N50.812": "Left testicular pain",
    "N50.819": "Testicular pain, unspecified",
    "N50.82": "Scrotal pain",
    "N50.89": "Other specified disorders of the male genital organs",
    "N53.19": "Other ejaculatory dysfunction",
    "N63.31": "Unspecified lump in axillary tail of the right breast",
    "N63.32": "Unspecified lump in axillary tail of the left breast",
    "N80.9": "Endometriosis, unspecified",
    "N83.201": "Unspecified ovarian cyst, right side",
    "N83.202": "Unspecified ovarian cyst, left side",
    "N83.209": "Unspecified ovarian cyst, unspecified side",
    "N84.0": "Polyp of corpus uteri",
    "N85.00": "Endometrial hyperplasia, unspecified",
    "N85.2": "Hypertrophy of uterus",
    "N85.9": "Noninflammatory disorder of uterus, unspecified",
    "N91.2": "Amenorrhea, unspecified",
    "N92.0": "Excessive and frequent menstruation with regular cycle",
    "N92.1": "Excessive and frequent menstruation with irregular cycle",
    "N92.6": "Irregular menstruation, unspecified",
    "N93.9": "Abnormal uterine and vaginal bleeding, unspecified",
    "N94.10": "Unspecified dyspareunia",
    "N94.6": "Dysmenorrhea, unspecified",
    "N95.0": "Postmenopausal bleeding",
    "N96": "Recurrent pregnancy loss",
    "N97.0": "Female infertility associated with anovulation",
    "N97.1": "Female infertility of tubal origin",
    "N97.2": "Female infertility of uterine origin",
    "N97.8": "Female infertility of other origin",
    "N97.9": "Female infertility, unspecified",
    "O20.9": "Hemorrhage in early pregnancy, unspecified",
    "O36.80X0": "Pregnancy with inconclusive fetal viability, not applicable or unspecified",
    "Q53.9": "Undescended testicle, unspecified",
    "Q61.3": "Polycystic kidney, unspecified",
    "R00.0": "Tachycardia, unspecified",
    "R00.1": "Bradycardia, unspecified",
    "R00.2": "Palpitations",
    "R01.1": "Cardiac murmur, unspecified",
    "R05.9": "Cough, unspecified",
    "R06.00": "Dyspnea, unspecified",
    "R06.02": "Shortness of breath",
    "R07.1": "Chest pain on breathing",
    "R07.81": "Pleurodynia",
    "R07.89": "Other chest pain",
    "R07.9": "Chest pain, unspecified",
    "R09.1": "Pleurisy",
    "R09.89": (
        "Other specified symptoms and signs involving the circulatory and respiratory systems"
    ),
    "R10.10": "Upper abdominal pain, unspecified",
    "R10.11": "Right upper quadrant pain",
    "R10.12": "Left upper quadrant pain",
    "R10.13": "Epigastric pain",
    "R10.20": "Pelvic and perineal pain unspecified side",
    "R10.21": "Pelvic and perineal pain right side",
    "R10.22": "Pelvic and perineal pain left side",
    "R10.23": "Pelvic and perineal pain bilateral",
    "R10.24": "Suprapubic pain",
    "R10.30": "Lower abdominal pain, unspecified",
    "R10.31": "Right lower quadrant pain",
    "R10.32": "Left lower quadrant pain",
    "R10.33": "Periumbilical pain",
    "R10.84": "Generalized abdominal pain",
    "R10.9": "Unspecified abdominal pain",
    "R10.A0": "Flank pain, unspecified side",
    "R10.A1": "Flank pain, right side",
    "R10.A2": "Flank pain, left side",
    "R10.A3": "Flank pain, bilateral",
    "R11.0": "Nausea",
    "R11.2": "Nausea with vomiting, unspecified",
    "R13.10": "Dysphagia, unspecified",
    "R14.0": "Abdominal distension (gaseous)",
    "R14.3": "Flatulence",
    "R16.0": "Hepatomegaly, not elsewhere classified",
    "R16.1": "Splenomegaly, not elsewhere classified",
    "R16.2": "Hepatomegaly with splenomegaly, not elsewhere classified",
    "R17": "Unspecified jaundice",
    "R18.8": "Other ascites",
    "R19.00": "Intra-abdominal and pelvic swelling, mass and lump, unspecified site",
    "R19.03": "Right lower quadrant abdominal swelling, mass and lump",
    "R19.04": "Left lower quadrant abdominal swelling, mass and lump",
    "R19.05": "Periumbilic swelling, mass or lump",
    "R19.06": "Epigastric swelling, mass or lump",
    "R19.09": "Other intra-abdominal and pelvic swelling, mass and lump",
    "R20.0": "Anesthesia of skin",
    "R20.2": "Paresthesia of skin",
    "R22.0": "Localized swelling, mass and lump, head",
    "R22.1": "Localized swelling, mass and lump, neck",
    "R22.2": "Localized swelling, mass and lump, trunk",
    "R22.30": "Localized swelling, mass and lump, unspecified upper limb",
    "R22.31": "Localized swelling, mass and lump, right upper limb",
    "R22.32": "Localized swelling, mass and lump, left upper limb",
    "R22.33": "Localized swelling, mass and lump, upper limb, bilateral",
    "R22.40": "Localized swelling, mass and lump, unspecified lower limb",
    "R22.41": "Localized swelling, mass and lump, right lower limb",
    "R22.42": "Localized swelling, mass and lump, left lower limb",
    "R22.43": "Localized swelling, mass and lump, lower limb, bilateral",
    "R22.9": "Localized swelling, mass and lump, unspecified",
    "R29.810": "Facial weakness",
    "R30.0": "Dysuria",
    "R31.0": "Gross hematuria",
    "R31.29": "Other microscopic hematuria",
    "R31.9": "Hematuria, unspecified",
    "R32": "Unspecified urinary incontinence",
    "R33.9": "Retention of urine, unspecified",
    "R35.0": "Frequency of micturition",
    "R35.1": "Nocturia",
    "R36.1": "Hematospermia",
    "R39.15": "Urgency of urination",
    "R39.9": "Unspecified symptoms and signs involving the genitourinary system",
    "R42": "Dizziness and giddiness",
    "R47.01": "Aphasia",
    "R49.0": "Dysphonia",
    "R51.9": "Headache, unspecified",
    "R52": "Pain, unspecified",
    "R53.1": "Weakness",
    "R55": "Syncope and collapse",
    "R59.0": "Localized enlarged lymph nodes",
    "R59.1": "Generalized enlarged lymph nodes",
    "R59.9": "Enlarged lymph nodes, unspecified",
    "R60.0": "Localized edema",
    "R63.4": "Abnormal weight loss",
    "R74.01": "Elevation of levels of liver transaminase levels",
    "R74.8": "Abnormal levels of other serum enzymes",
    "R80.9": "Proteinuria, unspecified",
    "R91.1": "Solitary pulmonary nodule",
    "R91.8": "Other nonspecific abnormal finding of lung field",
    "R93.1": "Abnormal findings on diagnostic imaging of heart and coronary circulation",
    "R93.2": "Abnormal findings on diagnostic imaging of liver and biliary tract",
    "R93.421": "Abnormal radiologic findings on diagnostic imaging of right kidney",
    "R93.422": "Abnormal radiologic findings on diagnostic imaging of left kidney",
    "R93.429": "Abnormal radiologic findings on diagnostic imaging of unspecified kidney",
    "R93.5": (
        "Abnormal findings on diagnostic imaging of other abdominal regions, including "
        "retroperitoneum"
    ),
    "R93.811": "Abnormal radiologic findings on diagnostic imaging of right testicle",
    "R93.812": "Abnormal radiologic findings on diagnostic imaging of left testicle",
    "R93.813": "Abnormal radiologic findings on diagnostic imaging of testicles, bilateral",
    "R93.819": "Abnormal radiologic findings on diagnostic imaging of unspecified testicle",
    "R93.89": "Abnormal findings on diagnostic imaging of other specified body structures",
    "R94.31": "Abnormal electrocardiogram [ECG] [EKG]",
    "R94.4": "Abnormal results of kidney function studies",
    "R94.5": "Abnormal results of liver function studies",
    "R94.6": "Abnormal results of thyroid function studies",
    "S19.9XXA": "Unspecified injury of neck, initial encounter",
    "S20.219A": "Contusion of unspecified front wall of thorax, initial encounter",
    "S20.229A": "Contusion of unspecified back wall of thorax, initial encounter",
    "S29.9XXA": "Unspecified injury of thorax, initial encounter",
    "S30.0XXA": "Contusion of lower back and pelvis, initial encounter",
    "S30.22XA": "Contusion of scrotum and testes, initial encounter",
    "S39.91XA": "Unspecified injury of abdomen, initial encounter",
    "S39.94XA": "Unspecified injury of external genitals, initial encounter",
    "T14.8XXA": "Other injury of unspecified body region, initial encounter",
    "T14.90XA": "Injury, unspecified, initial encounter",
    "Z01.810": "Encounter for preprocedural cardiovascular examination",
    "Z08": "Encounter for follow-up examination after completed treatment for malignant neoplasm",
    "Z09": (
        "Encounter for follow-up examination after completed treatment for conditions "
        "other than malignant neoplasm"
    ),
    "Z13.6": "Encounter for screening for cardiovascular disorders",
    "Z13.89": "Encounter for screening for other disorder",
    "Z31.41": "Encounter for fertility testing",
    "Z31.83": "Encounter for assisted reproductive fertility procedure cycle",
    "Z31.84": "Encounter for fertility preservation procedure",
    "Z31.89": "Encounter for other procreative management",
    "Z31.9": "Encounter for procreative management, unspecified",
    "Z32.01": "Encounter for pregnancy test, result positive",
    "Z34.91": "Encounter for supervision of normal pregnancy, unspecified, first trimester",
    "Z80.8": "Family history of malignant neoplasm of other organs or systems",
    "Z82.3": "Family history of stroke",
    "Z82.49": (
        "Family history of ischemic heart disease and other diseases of the circulatory system"
    ),
    "Z84.89": "Family history of other specified conditions",
    "Z85.3": "Personal history of malignant neoplasm of breast",
    "Z85.819": (
        "Personal history of malignant neoplasm of unspecified site of lip, oral cavity, "
        "and pharynx"
    ),
    "Z85.850": "Personal history of malignant neoplasm of thyroid",
    "Z86.19": "Personal history of other infectious and parasitic diseases",
    "Z86.718": "Personal history of other venous thrombosis and embolism",
    "Z86.73": (
        "Personal history of transient ischemic attack (TIA), and cerebral infarction "
        "without residual deficits"
    ),
    "Z87.19": "Personal history of other diseases of the digestive system",
    "Z87.440": "Personal history of urinary (tract) infections",
    "Z87.442": "Personal history of urinary calculi",
    "Z87.891": "Personal history of nicotine dependence",
    "Z90.49": "Acquired absence of other specified parts of digestive tract",
    "Z90.5": "Acquired absence of kidney",
    "Z95.2": "Presence of prosthetic heart valve",
    "Z95.828": "Presence of other vascular implants and grafts",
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
        "Pelvic pain": ("R10.20",),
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
        "Pelvic pain": ("R10.20",),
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
        "Pelvic pain": ("R10.20",),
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


def match_key(value: str) -> str:
    """Case, punctuation and spacing do not count when matching."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.lower()).split())


_BY_EXAM: dict[str, dict[str, tuple[str, ...]]] = {
    match_key(exam): {match_key(reason): codes for reason, codes in reasons.items()}
    for exam, reasons in EXAM_REASON_CODES.items()
}


@dataclass(frozen=True)
class Icd10Suggestion:
    codes: str  # "K30, R14.0", or "" for staff to fill in
    description: str  # "Functional dyspepsia; Abdominal distension (gaseous)"
    warning: str


def clean_text(value: str | None) -> str:
    return " ".join(unescape(value or "").split())


def suggest_icd10(
    exam_type: str | None, reason: str | None, reason_other: str | None
) -> Icd10Suggestion:
    """ICD-10 codes and diagnosis description for the patient's intake
    reason, with a warning that tells staff what to check or fill in."""
    exam = clean_text(exam_type)
    chosen = clean_text(reason)
    exam_reasons = _BY_EXAM.get(match_key(exam))
    manual = "Enter the ICD-10 codes and diagnosis manually."
    if exam_reasons is not None:
        # Every exam in the table also has a short list to pick from.
        manual = "Use Find ICD-10 Code to pick from the exam's list, or enter them manually."

    if not chosen:
        return Icd10Suggestion("", "", f"No reason for the exam is on file. {manual}")

    # Matched on exam and reason together: the same reason can mean different
    # codes on different exams, so an unknown exam is never guessed.
    if exam_reasons is None:
        return Icd10Suggestion(
            "", "", f'No ICD-10 codes are set up for the exam "{exam or "unknown"}". {manual}'
        )

    codes = exam_reasons.get(match_key(chosen))
    if codes is None:
        return Icd10Suggestion(
            "", "", f'No ICD-10 code is set up for the reason "{chosen}" on "{exam}". {manual}'
        )

    if not codes:
        other = clean_text(reason_other)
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
