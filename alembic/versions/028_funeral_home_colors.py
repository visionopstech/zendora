"""Move brand colors from director settings to funeral homes

Revision ID: 028_funeral_home_colors
Revises: 027_order_tracking_code
Create Date: 2026-12-14 14:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "028_funeral_home_colors"
down_revision: Union[str, None] = "027_order_tracking_code"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_PRIMARY_COLOR = "#4B2A3D"
DEFAULT_SECONDARY_COLOR = "#D5C9C0"


def upgrade() -> None:
    # Existing funeral homes receive the default colors. Director settings colors
    # are intentionally not migrated.
    op.add_column(
        "funeral_homes",
        sa.Column(
            "primary_color",
            sa.String(length=7),
            nullable=False,
            server_default=DEFAULT_PRIMARY_COLOR,
        ),
    )
    op.add_column(
        "funeral_homes",
        sa.Column(
            "secondary_color",
            sa.String(length=7),
            nullable=False,
            server_default=DEFAULT_SECONDARY_COLOR,
        ),
    )
    op.drop_column("director_settings", "primary_color")
    op.drop_column("director_settings", "secondary_color")


def downgrade() -> None:
    op.add_column(
        "director_settings",
        sa.Column("primary_color", sa.String(length=7), nullable=True),
    )
    op.add_column(
        "director_settings",
        sa.Column("secondary_color", sa.String(length=7), nullable=True),
    )
    op.drop_column("funeral_homes", "secondary_color")
    op.drop_column("funeral_homes", "primary_color")
