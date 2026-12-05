from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.common import (
    DeliveryAddress,
    DeliveryAddressResponse,
    EmailStr,
    FuneralHomeRef,
    UserRef,
)


class FamilyCreate(BaseModel):
    """Schema for creating a family admin account."""

    first_name: str = Field(..., min_length=1, max_length=255)
    last_name: str = Field(..., min_length=1, max_length=255)
    email: EmailStr
    deceased_first_name: str = Field(..., min_length=1, max_length=255)
    deceased_last_name: str = Field(..., min_length=1, max_length=255)
    address: DeliveryAddress
    director_id: Optional[UUID] = Field(
        None,
        description="Director to assign. SUPER_ADMIN only; directors are assigned to themselves.",
    )
    funeral_home_id: Optional[UUID] = Field(
        None,
        description="Funeral home to assign. SUPER_ADMIN only; omitted inherits from the director.",
    )


class FamilyUpdate(BaseModel):
    """Schema for a partial family admin update."""

    first_name: Optional[str] = Field(None, min_length=1, max_length=255)
    last_name: Optional[str] = Field(None, min_length=1, max_length=255)
    email: Optional[EmailStr] = None
    deceased_first_name: Optional[str] = Field(None, min_length=1, max_length=255)
    deceased_last_name: Optional[str] = Field(None, min_length=1, max_length=255)
    address: Optional[DeliveryAddress] = None
    is_active: Optional[bool] = None


class FamilyPasswordUpdate(BaseModel):
    """New Zendora password set by an authorized family manager."""

    new_password: str = Field(..., min_length=8)


class FamilyResponse(BaseModel):
    """A family admin enriched with funeral home and collection context."""

    id: UUID
    email: str
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    deceased_first_name: Optional[str] = None
    deceased_last_name: Optional[str] = None
    address: Optional[DeliveryAddressResponse] = None
    is_active: bool
    created_at: datetime
    funeral_home: Optional[FuneralHomeRef] = None
    director: Optional[UserRef] = None
    gift_collection_count: int = 0
    published_collection_id: Optional[UUID] = None
    published_collection_slug: Optional[str] = None

    class Config:
        from_attributes = True
