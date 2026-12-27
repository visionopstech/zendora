"""Add outbound Foveo collection lifecycle events

Revision ID: 032_foveo_outbound_events
Revises: 031_status_history_actor
Create Date: 2026-12-27 14:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "032_foveo_outbound_events"
down_revision: Union[str, None] = "031_status_history_actor"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "foveo_outbound_events",
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column("event", sa.String(length=50), nullable=False),
        sa.Column("foveo_stream_id", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "ix_foveo_outbound_events_event",
        "foveo_outbound_events",
        ["event"],
    )
    op.create_index(
        "ix_foveo_outbound_events_foveo_stream_id",
        "foveo_outbound_events",
        ["foveo_stream_id"],
    )
    op.create_index(
        "ix_foveo_outbound_events_status",
        "foveo_outbound_events",
        ["status"],
    )


def downgrade() -> None:
    op.drop_index("ix_foveo_outbound_events_status", table_name="foveo_outbound_events")
    op.drop_index(
        "ix_foveo_outbound_events_foveo_stream_id",
        table_name="foveo_outbound_events",
    )
    op.drop_index("ix_foveo_outbound_events_event", table_name="foveo_outbound_events")
    op.drop_table("foveo_outbound_events")
