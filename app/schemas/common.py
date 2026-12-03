from math import ceil
from typing import Annotated, Generic, List, Optional, Sequence, TypeVar
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from fastapi import Query
from pydantic import AfterValidator, BaseModel, WithJsonSchema

T = TypeVar("T")

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def _validate_email_address(value: str) -> str:
    """Validate email syntax while allowing reserved/special-use domains (e.g. .test)."""
    try:
        result = validate_email(
            value,
            check_deliverability=False,
            test_environment=True,
        )
    except EmailNotValidError as exc:
        raise ValueError(str(exc)) from exc
    return result.normalized


EmailStr = Annotated[
    str,
    AfterValidator(_validate_email_address),
    WithJsonSchema({"type": "string", "format": "email"}),
]


class DeliveryAddress(BaseModel):
    """Postal address used for deliveries and funeral home profiles."""

    street: str
    city: str
    state: str
    zip_code: str
    country: str = "USA"
    additional_info: Optional[str] = None


class DeliveryAddressResponse(BaseModel):
    """Persisted address, which may be incomplete when imported from Foveo."""

    street: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    country: Optional[str] = None
    additional_info: Optional[str] = None


class PaginatedResponse(BaseModel, Generic[T]):
    """Envelope returned by every paginated list endpoint."""

    items: List[T]
    total: int
    page: int
    page_size: int
    total_pages: int

    @classmethod
    def build(
        cls,
        items: Sequence[T],
        total: int,
        page: int,
        page_size: int,
    ) -> "PaginatedResponse[T]":
        return cls(
            items=list(items),
            total=total,
            page=page,
            page_size=page_size,
            total_pages=ceil(total / page_size) if page_size else 0,
        )


class PaginationParams:
    """Query parameters shared by paginated endpoints."""

    def __init__(
        self,
        page: int = Query(1, ge=1, description="1-based page number"),
        page_size: int = Query(
            DEFAULT_PAGE_SIZE,
            ge=1,
            le=MAX_PAGE_SIZE,
            description=f"Items per page (max {MAX_PAGE_SIZE})",
        ),
    ):
        self.page = page
        self.page_size = page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        return self.page_size


class UserRef(BaseModel):
    """Compact user reference embedded in list responses."""

    id: UUID
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    email: str

    class Config:
        from_attributes = True


class FuneralHomeRef(BaseModel):
    """Compact funeral home reference embedded in list responses."""

    id: UUID
    name: str

    class Config:
        from_attributes = True


class GiftCollectionRef(BaseModel):
    """Compact gift collection reference embedded in list responses."""

    id: UUID
    title: Optional[str] = None
    public_slug: str

    class Config:
        from_attributes = True
