"""add the patient's email and clinical details from the fax

Comprehend now sends Diagnosis, DiagnosticStudies, ICDCodes, UltrasoundExamType
and PatientEmail. As with the address (0016), the extracted tables keep what the
fax said and the referral card holds the copy staff can correct:

  cc_fp_fax             + icd_codes, ultrasound_exam_type
                          (diagnoses_raw and diagnostic_studies_raw exist)
  cc_fp_fax_patient     + email
  cc_fp_referral_board  + diagnosis, diagnostic_studies, icd_codes,
                          ultrasound_exam_type (email exists)

Existing referrals are filled from the stored webhook bodies. Only faxes with a
single card are filled: with several patients there is no telling whose value it
is. An email already on a card is never replaced.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The newest stored delivery of each fax.
_LATEST = """
    SELECT DISTINCT ON (fax_id) fax_id, payload
      FROM cc_fp_comprehend_payload
     WHERE fax_id IS NOT NULL
     ORDER BY fax_id, id DESC
"""

_ONE_CARD = """
    NOT EXISTS (
        SELECT 1 FROM cc_fp_referral_board AS o
         WHERE o.fax_id = b.fax_id AND o.id <> b.id
    )
"""

_EMAIL = r"^[^@[:space:],;<>()]+@[^@[:space:],;<>()]+\.[^@[:space:],;<>()]+$"


def _items(key: str) -> str:
    """The key's value as a JSON array, whether it arrived as one or as text."""
    value = f"d.payload -> '{key}'"

    return (
        f"CASE jsonb_typeof({value}) WHEN 'array' THEN {value} "
        f"WHEN 'string' THEN jsonb_build_array({value}) ELSE '[]'::jsonb END"
    )


def _text(key: str) -> str:
    return (
        f"(SELECT string_agg(btrim(v), '; ') FROM jsonb_array_elements_text({_items(key)}) AS v "
        "WHERE btrim(v) <> '')"
    )


def _codes(key: str) -> str:
    return (
        f"(SELECT array_agg(btrim(c)) FROM jsonb_array_elements_text({_items(key)}) AS v, "
        "regexp_split_to_table(v, '[,;]') AS c WHERE btrim(c) <> '')"
    )


def upgrade() -> None:
    op.add_column("cc_fp_fax", sa.Column("icd_codes", postgresql.ARRAY(sa.Text())))
    op.add_column("cc_fp_fax", sa.Column("ultrasound_exam_type", sa.Text()))
    op.add_column("cc_fp_fax_patient", sa.Column("email", sa.String(255)))
    op.add_column("cc_fp_referral_board", sa.Column("diagnosis", sa.Text()))
    op.add_column("cc_fp_referral_board", sa.Column("diagnostic_studies", sa.Text()))
    op.add_column("cc_fp_referral_board", sa.Column("icd_codes", postgresql.ARRAY(sa.Text())))
    op.add_column("cc_fp_referral_board", sa.Column("ultrasound_exam_type", sa.Text()))

    op.execute(
        f"""
        UPDATE cc_fp_fax AS f
           SET icd_codes = {_codes("ICDCodes")},
               ultrasound_exam_type = {_text("UltrasoundExamType")},
               diagnoses_raw = COALESCE({_text("Diagnosis")}, f.diagnoses_raw),
               diagnostic_studies_raw =
                   COALESCE({_text("DiagnosticStudies")}, f.diagnostic_studies_raw)
          FROM ({_LATEST}) AS d
         WHERE d.fax_id = f.id
        """
    )

    op.execute(
        f"""
        UPDATE cc_fp_referral_board AS b
           SET diagnosis = f.diagnoses_raw,
               diagnostic_studies = f.diagnostic_studies_raw,
               icd_codes = f.icd_codes,
               ultrasound_exam_type = f.ultrasound_exam_type
          FROM cc_fp_fax AS f
         WHERE f.id = b.fax_id
           AND {_ONE_CARD}
        """
    )

    # The first usable address in PatientEmail.
    email = (
        f"(SELECT btrim(v) FROM jsonb_array_elements_text({_items('PatientEmail')}) AS v "
        f"WHERE btrim(v) ~ '{_EMAIL}' AND length(btrim(v)) <= 150 LIMIT 1)"
    )

    op.execute(
        f"""
        UPDATE cc_fp_fax_patient AS p
           SET email = {email}
          FROM ({_LATEST}) AS d
         WHERE d.fax_id = p.fax_id
           AND NOT EXISTS (
               SELECT 1 FROM cc_fp_fax_patient AS o
                WHERE o.fax_id = p.fax_id AND o.id <> p.id
           )
        """
    )

    op.execute(
        f"""
        UPDATE cc_fp_referral_board AS b
           SET email = {email}
          FROM ({_LATEST}) AS d
         WHERE d.fax_id = b.fax_id
           AND b.email IS NULL
           AND {_ONE_CARD}
        """
    )


def downgrade() -> None:
    # Emails filled into cc_fp_referral_board.email stay: the column is older.
    op.drop_column("cc_fp_referral_board", "ultrasound_exam_type")
    op.drop_column("cc_fp_referral_board", "icd_codes")
    op.drop_column("cc_fp_referral_board", "diagnostic_studies")
    op.drop_column("cc_fp_referral_board", "diagnosis")
    op.drop_column("cc_fp_fax_patient", "email")
    op.drop_column("cc_fp_fax", "ultrasound_exam_type")
    op.drop_column("cc_fp_fax", "icd_codes")
