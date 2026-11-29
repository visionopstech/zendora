"""Add preferred delivery location to gift collections

Revision ID: 025_preferred_delivery_location
Revises: 024_order_delivery_address
Create Date: 2026-11-29 08:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "025_preferred_delivery_location"
down_revision: Union[str, None] = "024_order_delivery_address"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "gift_collections",
        sa.Column("preferred_delivery_location", sa.String(length=50), nullable=True),
    )
    op.create_check_constraint(
        "ck_gift_collections_preferred_delivery_location",
        "gift_collections",
        (
            "preferred_delivery_location IS NULL OR "
            "preferred_delivery_location IN ('self', 'funeral_home')"
        ),
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_gift_collections_preferred_delivery_location",
        "gift_collections",
        type_="check",
    )
    op.drop_column("gift_collections", "preferred_delivery_location")
