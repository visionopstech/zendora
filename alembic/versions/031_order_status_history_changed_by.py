"""Record who changed an order status

Revision ID: 031_status_history_actor
Revises: 030_dedupe_status_history
Create Date: 2026-12-20 17:50:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "031_status_history_actor"
down_revision: Union[str, None] = "030_dedupe_status_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "order_status_history",
        sa.Column("changed_by_id", sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "fk_order_status_history_changed_by_id",
        "order_status_history",
        "users",
        ["changed_by_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "idx_order_status_history_changed_by_id",
        "order_status_history",
        ["changed_by_id"],
    )
    # Checkout is the visitor's action; later payment events stay unattributed.
    op.execute(
        """
        UPDATE order_status_history AS history
        SET changed_by_id = orders.visitor_id
        FROM orders
        WHERE history.order_id = orders.id
          AND history.status = 'PENDING'
          AND history.changed_by_id IS NULL
        """
    )


def downgrade() -> None:
    op.drop_index(
        "idx_order_status_history_changed_by_id",
        table_name="order_status_history",
    )
    op.drop_constraint(
        "fk_order_status_history_changed_by_id",
        "order_status_history",
        type_="foreignkey",
    )
    op.drop_column("order_status_history", "changed_by_id")
