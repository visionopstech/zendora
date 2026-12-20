from datetime import datetime
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import DeliveryAddress, DeliveryAddressResponse, EmailStr, UserRef

HEX_COLOR_PATTERN = r"^#[0-9A-Fa-f]{6}$"


class FuneralHomeBase(BaseModel):
    """Shared funeral home fields."""

    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=50)
    address: Optional[DeliveryAddress] = None
    logo_url: Optional[str] = None
    primary_color: Optional[str] = Field(None, pattern=HEX_COLOR_PATTERN)
    secondary_color: Optional[str] = Field(None, pattern=HEX_COLOR_PATTERN)


class FuneralHomeCreate(FuneralHomeBase):
    """Schema for creating a funeral home (SUPER_ADMIN)."""

    director_id: Optional[UUID] = Field(
        None,
        description="Optionally assign an existing DIRECTOR user at creation time",
    )
    password: Optional[str] = Field(
        None,
        min_length=8,
        description=(
            "When set, create a DIRECTOR account from the funeral home email, "
            "phone, and this password, then assign that director as the main contact"
        ),
    )
    profit_percentage: Optional[Decimal] = Field(
        None,
        ge=0,
        le=100,
        description="Director commission rate for this funeral home (SUPER_ADMIN only)",
    )

    @model_validator(mode="after")
    def validate_director_provisioning(self):
        if self.password and self.director_id:
            raise ValueError("Provide either password or director_id, not both")
        if self.password and not self.email:
            raise ValueError("Email is required to create the director account")
        return self


class FuneralHomeUpdate(BaseModel):
    """Schema for updating a funeral home."""

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=50)
    address: Optional[DeliveryAddress] = None
    logo_url: Optional[str] = None
    primary_color: Optional[str] = Field(None, pattern=HEX_COLOR_PATTERN)
    secondary_color: Optional[str] = Field(None, pattern=HEX_COLOR_PATTERN)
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
    primary_color: str
    secondary_color: str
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
