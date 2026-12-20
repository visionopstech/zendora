from datetime import datetime
from typing import Any, Optional
import re

from jinja2 import ChainableUndefined
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundException
from app.models.email_template import EmailTemplate
from app.services.email_template_defaults import (
    DEFAULT_EMAIL_TEMPLATES,
    FALLBACKS,
)

_jinja_env = SandboxedEnvironment(
    autoescape=True,
    undefined=ChainableUndefined,
)
_LEFTOVER_PLACEHOLDER = re.compile(r"\{\{\s*[^}]+\s*\}\}")

_TEMPLATE_COLUMNS = (
    "slug",
    "name",
    "subject",
    "body",
    "description",
    "available_variables",
    "is_active",
    "code",
    "stakeholder",
    "recipient",
    "approval_status",
    "trigger_event",
)


def with_fallbacks(context: dict[str, Any]) -> dict[str, Any]:
    """Fill missing or empty placeholder values so raw {{tags}} never ship."""
    merged = dict(FALLBACKS)
    for key, value in (context or {}).items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        merged[key] = value
    return merged


def strip_leftover_placeholders(text: str) -> str:
    return _LEFTOVER_PLACEHOLDER.sub("", text or "")


class EmailTemplateService:
    """Load, update, and render slug-keyed email templates."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def list(self) -> list[EmailTemplate]:
        result = await self.db.execute(
            select(EmailTemplate).order_by(EmailTemplate.code, EmailTemplate.slug)
        )
        return list(result.scalars().all())

    async def get_by_slug(self, slug: str) -> Optional[EmailTemplate]:
        result = await self.db.execute(
            select(EmailTemplate).where(EmailTemplate.slug == slug)
        )
        return result.scalar_one_or_none()

    async def update(
        self,
        slug: str,
        *,
        name: Optional[str] = None,
        subject: Optional[str] = None,
        body: Optional[str] = None,
        description: Optional[str] = None,
        is_active: Optional[bool] = None,
        approval_status: Optional[str] = None,
    ) -> EmailTemplate:
        template = await self.get_by_slug(slug)
        if not template:
            raise NotFoundException("Email template not found")

        if name is not None:
            template.name = name
        if subject is not None:
            template.subject = subject
        if body is not None:
            template.body = body
        if description is not None:
            template.description = description
        if is_active is not None:
            template.is_active = is_active
        if approval_status is not None:
            template.approval_status = approval_status
        if template.approval_status == "rejected":
            template.is_active = False

        template.updated_at = datetime.utcnow()
        await self.db.flush()
        await self.db.refresh(template)
        return template

    def render(self, subject: str, body: str, context: dict[str, Any]) -> tuple[str, str]:
        """Render subject and HTML body with the given context."""
        safe_context = with_fallbacks(context)
        rendered_subject = _jinja_env.from_string(subject).render(**safe_context)
        rendered_body = _jinja_env.from_string(body).render(**safe_context)
        return (
            strip_leftover_placeholders(rendered_subject),
            strip_leftover_placeholders(rendered_body),
        )


async def ensure_default_email_templates(db: AsyncSession) -> None:
    """Insert any missing Beyond Flowers templates without overwriting edits."""
    result = await db.execute(select(EmailTemplate.slug))
    existing = set(result.scalars().all())
    created = False
    for row in DEFAULT_EMAIL_TEMPLATES:
        if row["slug"] in existing:
            continue
        db.add(EmailTemplate(**{key: row[key] for key in _TEMPLATE_COLUMNS}))
        created = True
    if created:
        await db.commit()
