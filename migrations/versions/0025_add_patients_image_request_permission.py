"""add patients.image_request permission

The "Notify sonographer to send images" button on a patient profile asks
scanx-notification-service to post its "Send Images to Patient" Google Chat
card. Nothing is stored in this database for it (the service keeps the
image_delivery row); only the permission is added, granted like
patients.image_invoice (0022) to every role that holds patients.view.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSION_CODE = "patients.image_request"


def upgrade() -> None:
    connection = op.get_bind()

    connection.execute(
        sa.text(
            """
            INSERT INTO cc_permissions (code, module, name, description, is_active)
            VALUES (
                :code,
                'patients',
                'Notify Sonographer To Send Images',
                'Ask the sonographer in Google Chat to send a patient their ultrasound images.',
                TRUE
            )
            ON CONFLICT (code) DO NOTHING
            """
        ),
        {"code": PERMISSION_CODE},
    )

    connection.execute(
        sa.text(
            """
            INSERT INTO cc_role_permissions (role_id, permission_id)
            SELECT DISTINCT rp.role_id, (SELECT id FROM cc_permissions WHERE code = :code)
            FROM cc_role_permissions rp
            JOIN cc_permissions p ON p.id = rp.permission_id
            WHERE p.code = 'patients.view'
              AND NOT EXISTS (
                  SELECT 1
                  FROM cc_role_permissions existing
                  WHERE existing.role_id = rp.role_id
                    AND existing.permission_id = (
                        SELECT id FROM cc_permissions WHERE code = :code
                    )
              )
            """
        ),
        {"code": PERMISSION_CODE},
    )


def downgrade() -> None:
    connection = op.get_bind()

    connection.execute(
        sa.text(
            """
            DELETE FROM cc_role_permissions
            WHERE permission_id IN (SELECT id FROM cc_permissions WHERE code = :code)
            """
        ),
        {"code": PERMISSION_CODE},
    )

    connection.execute(
        sa.text("DELETE FROM cc_permissions WHERE code = :code"),
        {"code": PERMISSION_CODE},
    )
