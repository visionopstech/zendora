import enum
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, String, Text
from sqlalchemy.dialects.postgresql import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class EmailTemplateSlug(str, enum.Enum):
    """Stable Beyond Flowers communication IDs used to look up templates."""

    FD_01 = "fd-01"
    FD_02 = "fd-02"
    FD_03 = "fd-03"
    FD_04 = "fd-04"
    FD_05 = "fd-05"
    FD_06 = "fd-06"
    FD_07 = "fd-07"
    FD_08 = "fd-08"
    FD_09 = "fd-09"
    FAM_01 = "fam-01"
    FAM_02 = "fam-02"
    FAM_03 = "fam-03"
    FAM_04 = "fam-04"
    FAM_05 = "fam-05"
    FAM_06 = "fam-06"
    FAM_07 = "fam-07"
    FAM_08 = "fam-08"
    FAM_09 = "fam-09"
    VEN_01 = "ven-01"
    VEN_02 = "ven-02"
    VEN_03 = "ven-03"
    VEN_04 = "ven-04"
    VEN_05 = "ven-05"
    VEN_06 = "ven-06"
    VEN_07 = "ven-07"
    VEN_08 = "ven-08"
    PUR_01 = "pur-01"
    PUR_02 = "pur-02"
    PUR_03 = "pur-03"
    PUR_04 = "pur-04"
    PUR_05 = "pur-05"
    PUR_06 = "pur-06"
    PUR_07 = "pur-07"
    PUR_08 = "pur-08"
    ADM_01 = "adm-01"
    ADM_02 = "adm-02"
    ADM_03 = "adm-03"
    ADM_04 = "adm-04"
    ADM_05 = "adm-05"
    ADM_06 = "adm-06"
    ADM_07 = "adm-07"
    ADM_08 = "adm-08"
    ADM_09 = "adm-09"


class EmailTemplate(Base):
    """A super-admin-editable email subject and body, looked up by slug."""

    __tablename__ = "email_templates"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default="gen_random_uuid()",
    )
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    available_variables: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)
    stakeholder: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, index=True)
    recipient: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    approval_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    trigger_event: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False,
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        onupdate=datetime.utcnow,
        nullable=True,
    )

    def __repr__(self) -> str:
        return f"<EmailTemplate(slug={self.slug}, name={self.name})>"
