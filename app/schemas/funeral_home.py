from datetime import datetime
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.common import DeliveryAddress, DeliveryAddressResponse, EmailStr, UserRef


class FuneralHomeBase(BaseModel):
    """Shared funeral home fields."""

    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=50)
    address: Optional[DeliveryAddress] = None
    logo_url: Optional[str] = None


class FuneralHomeCreate(FuneralHomeBase):
    """Schema for creating a funeral home (SUPER_ADMIN)."""

    director_id: Optional[UUID] = Field(
        None,
        description="Optionally assign a DIRECTOR user at creation time",
    )
    profit_percentage: Optional[Decimal] = Field(
        None,
        ge=0,
        le=100,
        description="Director commission rate for this funeral home (SUPER_ADMIN only)",
    )


class FuneralHomeUpdate(BaseModel):
    """Schema for updating a funeral home."""

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=50)
    address: Optional[DeliveryAddress] = None
    logo_url: Optional[str] = None
    is_active: Optional[bool] = None
    profit_percentage: Optional[Decimal] = Field(None, ge=0, le=100)


class AssignDirectorRequest(BaseModel):
    """Schema for adding a director to a funeral home."""

    user_id: UUID
    is_main: bool = False


class SetMainDirectorRequest(BaseModel):
    """Schema for designating the main director of a funeral home."""

    user_id: UUID


class FuneralHomeResponse(FuneralHomeBase):
    """Funeral home response."""

    id: UUID
    address: Optional[DeliveryAddressResponse] = None
    director_id: Optional[UUID] = None
    director: Optional[UserRef] = None
    directors: List[UserRef] = Field(default_factory=list)
    is_active: bool
    profit_percentage: Optional[Decimal] = None
    family_count: int = 0
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True
