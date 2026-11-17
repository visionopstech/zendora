"""Snapshot the collection delivery address on orders

Revision ID: 024_order_delivery_address
Revises: 023_foveo_collection_link
Create Date: 2026-11-17 15:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "024_order_delivery_address"
down_revision: Union[str, None] = "023_foveo_collection_link"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("delivery_address", sa.JSON(), nullable=True),
    )
    # Backfill existing orders from their collection's current address.
    op.execute(
        """
        UPDATE orders
        SET delivery_address = gift_collections.delivery_address
        FROM gift_collections
        WHERE gift_collections.id = orders.gift_collection_id
          AND orders.delivery_address IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("orders", "delivery_address")
