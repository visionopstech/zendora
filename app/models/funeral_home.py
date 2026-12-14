import uuid
from datetime import datetime
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

DEFAULT_PRIMARY_COLOR = "#4B2A3D"
DEFAULT_SECONDARY_COLOR = "#D5C9C0"


class FuneralHome(Base):
    """A funeral home acts as the workspace that scopes directors and families."""

    __tablename__ = "funeral_homes"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default="gen_random_uuid()",
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    address: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    logo_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # Brand colors (hex) shown on the public pages of this funeral home.
    primary_color: Mapped[str] = mapped_column(
        String(7),
        nullable=False,
        default=DEFAULT_PRIMARY_COLOR,
        server_default=DEFAULT_PRIMARY_COLOR,
    )
    secondary_color: Mapped[str] = mapped_column(
        String(7),
        nullable=False,
        default=DEFAULT_SECONDARY_COLOR,
        server_default=DEFAULT_SECONDARY_COLOR,
    )

    # A funeral home has at most one director.
    director_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
        index=True,
    )

    # Foveo identity (set only by the Foveo sync integration)
    foveo_funeral_home_id: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True, unique=True, index=True
    )

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    profit_percentage: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )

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

    director: Mapped[Optional["User"]] = relationship(
        "User",
        back_populates="directed_funeral_home",
        foreign_keys=[director_id],
    )

    members: Mapped[List["User"]] = relationship(
        "User",
        back_populates="funeral_home",
        foreign_keys="User.funeral_home_id",
    )

    default_gift_collections: Mapped[List["DefaultGiftCollection"]] = relationship(
        "DefaultGiftCollection",
        back_populates="funeral_home",
    )

    banner_presets: Mapped[List["BannerPreset"]] = relationship(
        "BannerPreset",
        back_populates="funeral_home",
    )

    gift_collections: Mapped[List["GiftCollection"]] = relationship(
        "GiftCollection",
        back_populates="funeral_home",
    )

    products: Mapped[List["Product"]] = relationship(
        "Product",
        back_populates="funeral_home",
    )

    def __repr__(self) -> str:
        return f"<FuneralHome(id={self.id}, name={self.name}, director_id={self.director_id})>"


Index("idx_funeral_homes_name", FuneralHome.name)
Index("idx_funeral_homes_is_active", FuneralHome.is_active)
Index("idx_funeral_homes_foveo_funeral_home_id", FuneralHome.foveo_funeral_home_id)
