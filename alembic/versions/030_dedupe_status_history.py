"""Remove consecutive duplicate order status history rows

Revision ID: 030_dedupe_status_history
Revises: 029_beyond_flowers_emails
Create Date: 2026-12-20 17:15:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "030_dedupe_status_history"
down_revision: Union[str, None] = "029_beyond_flowers_emails"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Concurrent payment handlers could append the same transition twice.
    # Keep the earliest row in each consecutive run of identical statuses.
    op.execute(
        """
        WITH ordered AS (
            SELECT
                id,
                status,
                LAG(status) OVER (
                    PARTITION BY order_id
                    ORDER BY changed_at, id
                ) AS previous_status
            FROM order_status_history
        )
        DELETE FROM order_status_history
        WHERE id IN (
            SELECT id FROM ordered WHERE status = previous_status
        )
        """
    )


def downgrade() -> None:
    # Duplicate history rows cannot be reconstructed.
    pass
