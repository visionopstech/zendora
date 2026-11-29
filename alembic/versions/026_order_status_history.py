"""Add timestamped order status history

Revision ID: 026_order_status_history
Revises: 025_preferred_delivery_location
Create Date: 2026-11-29 08:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "026_order_status_history"
down_revision: Union[str, None] = "025_preferred_delivery_location"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "order_status_history",
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_order_status_history_order_id",
        "order_status_history",
        ["order_id"],
    )
    op.create_index(
        "idx_order_status_history_status",
        "order_status_history",
        ["status"],
    )

    op.execute(
        """
        INSERT INTO order_status_history (id, order_id, status, changed_at)
        SELECT gen_random_uuid(), id, 'PENDING', created_at
        FROM orders
        """
    )
    op.execute(
        """
        INSERT INTO order_status_history (id, order_id, status, changed_at)
        SELECT gen_random_uuid(), id, 'PAID', paid_at
        FROM orders
        WHERE paid_at IS NOT NULL
        """
    )
    op.execute(
        """
        INSERT INTO order_status_history (id, order_id, status, changed_at)
        SELECT
            gen_random_uuid(),
            id,
            status,
            COALESCE(updated_at, paid_at, created_at)
        FROM orders
        WHERE status NOT IN ('PENDING', 'PAID')
           OR (status = 'PAID' AND paid_at IS NULL)
        """
    )


def downgrade() -> None:
    op.drop_index(
        "idx_order_status_history_status",
        table_name="order_status_history",
    )
    op.drop_index(
        "idx_order_status_history_order_id",
        table_name="order_status_history",
    )
    op.drop_table("order_status_history")
