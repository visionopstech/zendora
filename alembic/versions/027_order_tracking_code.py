"""Add sequential order tracking codes

Revision ID: 027_order_tracking_code
Revises: 026_order_status_history
Create Date: 2026-12-03 13:06:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "027_order_tracking_code"
down_revision: Union[str, None] = "026_order_status_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add the column without a default first so PostgreSQL does not rewrite the
    # table while holding the initial ALTER TABLE lock.
    op.execute("CREATE SEQUENCE order_tracking_code_seq START WITH 1000 INCREMENT BY 1")
    op.add_column(
        "orders",
        sa.Column("tracking_code", sa.Integer(), nullable=True),
    )

    # Existing orders receive stable, consecutive codes in creation order.
    op.execute(
        """
        WITH ranked_orders AS (
            SELECT
                id,
                999 + ROW_NUMBER() OVER (ORDER BY created_at, id) AS tracking_code
            FROM orders
        )
        UPDATE orders
        SET tracking_code = ranked_orders.tracking_code
        FROM ranked_orders
        WHERE orders.id = ranked_orders.id
        """
    )

    # The next insert gets max(existing code) + 1, or 1000 on an empty table.
    op.execute(
        """
        SELECT setval(
            'order_tracking_code_seq',
            COALESCE((SELECT MAX(tracking_code) FROM orders), 1000),
            EXISTS (SELECT 1 FROM orders)
        )
        """
    )
    op.execute(
        """
        ALTER TABLE orders
        ALTER COLUMN tracking_code
        SET DEFAULT nextval('order_tracking_code_seq'::regclass)
        """
    )
    op.execute(
        "ALTER SEQUENCE order_tracking_code_seq OWNED BY orders.tracking_code"
    )
    op.alter_column("orders", "tracking_code", nullable=False)
    op.create_unique_constraint(
        "uq_orders_tracking_code",
        "orders",
        ["tracking_code"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_orders_tracking_code", "orders", type_="unique")
    op.alter_column("orders", "tracking_code", server_default=None)
    op.execute("ALTER SEQUENCE order_tracking_code_seq OWNED BY NONE")
    op.drop_column("orders", "tracking_code")
    op.execute("DROP SEQUENCE order_tracking_code_seq")
