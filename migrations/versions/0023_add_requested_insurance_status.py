"""add the Requested Insurance board column

A patient who wants to use insurance is returned to the referring physician with
the "Insurance - send back to referring physician" fax. Once that fax is sent the
card moves to this new, closed column, shown next to Appointment Booked.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # board_order 75 sits between Appointment Booked (70) and Not Referrals (80).
    op.execute(
        """
        INSERT INTO cc_fp_status
            (code, label, board_order, is_open, on_board, hide_after_days)
        VALUES
            ('requested_insurance', 'Requested Insurance', 75, FALSE, TRUE, 30)
        ON CONFLICT (code) DO NOTHING
        """
    )


def downgrade() -> None:
    # Cards already in the column go back to Ready for Contact so the status row
    # can be removed without breaking the foreign keys.
    op.execute(
        """
        UPDATE cc_fp_referral_board
        SET status = 'ready_for_contact'
        WHERE status = 'requested_insurance'
        """
    )
    op.execute(
        """
        DELETE FROM cc_fp_referral_status_history
        WHERE from_status = 'requested_insurance' OR to_status = 'requested_insurance'
        """
    )
    op.execute("DELETE FROM cc_fp_status WHERE code = 'requested_insurance'")
