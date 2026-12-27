import enum
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class FoveoOutboundEventType(str, enum.Enum):
    """Lifecycle events Zendora pushes to Foveo."""

    COLLECTION_INACTIVE = "collection.inactive"
    COLLECTION_ACTIVE = "collection.active"
    COLLECTION_DELETED = "collection.deleted"


class FoveoOutboundEventStatus(str, enum.Enum):
    """Delivery state of one outbound Foveo event."""

    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class FoveoOutboundEvent(Base):
    """Durable outbox row for a Zendora → Foveo collection lifecycle event."""

    __tablename__ = "foveo_outbound_events"

    event_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    foveo_stream_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        default=FoveoOutboundEventStatus.PENDING.value,
        nullable=False,
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False,
    )
    delivered_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    def __repr__(self) -> str:
        return (
            f"<FoveoOutboundEvent(event_id={self.event_id}, event={self.event}, "
            f"status={self.status})>"
        )
