"""Replace email templates with Beyond Flowers communications catalog

Revision ID: 029_beyond_flowers_emails
Revises: 028_funeral_home_colors
Create Date: 2026-12-20 16:30:00.000000

"""
from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSON

from app.services.email_template_defaults import DEFAULT_EMAIL_TEMPLATES

revision: str = "029_beyond_flowers_emails"
down_revision: Union[str, None] = "028_funeral_home_colors"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("email_templates", sa.Column("code", sa.String(length=20), nullable=True))
    op.add_column("email_templates", sa.Column("stakeholder", sa.String(length=50), nullable=True))
    op.add_column("email_templates", sa.Column("recipient", sa.String(length=255), nullable=True))
    op.add_column(
        "email_templates",
        sa.Column(
            "approval_status",
            sa.String(length=20),
            nullable=False,
            server_default="pending",
        ),
    )
    op.add_column("email_templates", sa.Column("trigger_event", sa.Text(), nullable=True))
    op.create_index("idx_email_templates_code", "email_templates", ["code"])
    op.create_index("idx_email_templates_stakeholder", "email_templates", ["stakeholder"])

    connection = op.get_bind()
    connection.execute(sa.text("DELETE FROM email_templates"))

    templates_table = sa.table(
        "email_templates",
        sa.column("slug", sa.String),
        sa.column("name", sa.String),
        sa.column("subject", sa.Text),
        sa.column("body", sa.Text),
        sa.column("description", sa.Text),
        sa.column("available_variables", JSON),
        sa.column("is_active", sa.Boolean),
        sa.column("code", sa.String),
        sa.column("stakeholder", sa.String),
        sa.column("recipient", sa.String),
        sa.column("approval_status", sa.String),
        sa.column("trigger_event", sa.Text),
        sa.column("created_at", sa.DateTime),
    )
    now = datetime.utcnow()
    op.bulk_insert(
        templates_table,
        [
            {
                "slug": row["slug"],
                "name": row["name"],
                "subject": row["subject"],
                "body": row["body"],
                "description": row.get("description"),
                "available_variables": row.get("available_variables") or [],
                "is_active": row.get("is_active", True),
                "code": row.get("code"),
                "stakeholder": row.get("stakeholder"),
                "recipient": row.get("recipient"),
                "approval_status": row.get("approval_status") or "pending",
                "trigger_event": row.get("trigger_event"),
                "created_at": now,
            }
            for row in DEFAULT_EMAIL_TEMPLATES
        ],
    )


def downgrade() -> None:
    op.drop_index("idx_email_templates_stakeholder", table_name="email_templates")
    op.drop_index("idx_email_templates_code", table_name="email_templates")
    op.drop_column("email_templates", "trigger_event")
    op.drop_column("email_templates", "approval_status")
    op.drop_column("email_templates", "recipient")
    op.drop_column("email_templates", "stakeholder")
    op.drop_column("email_templates", "code")
