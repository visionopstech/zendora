import re
from uuid import UUID
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Optional, List
from datetime import datetime
from sqlalchemy.inspection import inspect as sa_inspect

from app.models.gift_collection import GiftCollectionStatus, PreferredDeliveryLocation
from app.schemas.common import (
    DeliveryAddress,
    DeliveryAddressResponse,
    FuneralHomeRef,
    UserRef,
)
from app.schemas.product import ProductImageResponse
from app.schemas.settings import (
    CombinedSettingsResponse,
    DirectorSettingsResponse,
    GiftCollectionSettingsResponse,
)


class GiftCollectionCustomization(BaseModel):
    """Gift collection customization settings."""
    logo_url: Optional[str] = None
    header_image_url: Optional[str] = None
    primary_color: Optional[str] = Field(None, pattern=r'^#[0-9A-Fa-f]{6}$')
    secondary_color: Optional[str] = Field(None, pattern=r'^#[0-9A-Fa-f]{6}$')


class GiftCollectionBase(BaseModel):
    """Base gift collection schema."""
    title: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    logo_url: Optional[str] = None
    header_image_url: Optional[str] = None
    primary_color: Optional[str] = Field(None, pattern=r'^#[0-9A-Fa-f]{6}$')
    secondary_color: Optional[str] = Field(None, pattern=r'^#[0-9A-Fa-f]{6}$')
    delivery_address: Optional[DeliveryAddress] = None
    preferred_delivery_location: Optional[PreferredDeliveryLocation] = None


class GiftCollectionProductInput(BaseModel):
    """Schema for gift input when creating/updating a collection."""
    product_id: UUID
    quantity: int = Field(default=1, ge=1)


PUBLIC_SLUG_PATTERN = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
_NON_SLUG_CHARS = re.compile(r'[^a-z0-9]+')

PUBLIC_SLUG_MIN_LENGTH = 3
PUBLIC_SLUG_MAX_LENGTH = 100

PUBLIC_SLUG_DESCRIPTION = (
    "Public URL slug for the collection. Lowercase letters, numbers and "
    "hyphens only; must be unique across the system."
)


def public_slug_from_title(
    title: Optional[str],
    *,
    max_length: int = PUBLIC_SLUG_MAX_LENGTH,
) -> Optional[str]:
    """
    Turn a collection title into a public-slug candidate.

    Lowercases the title, replaces runs of non-alphanumeric characters with a
    single hyphen, and returns None when the result is empty or too short.
    """
    if not title or not str(title).strip():
        return None
    slug = _NON_SLUG_CHARS.sub("-", str(title).strip().lower()).strip("-")
    if not slug:
        return None
    slug = slug[:max_length].rstrip("-")
    if len(slug) < PUBLIC_SLUG_MIN_LENGTH:
        return None
    return slug


def _normalize_public_slug(value):
    """Trim and lowercase a slug before validation."""
    if isinstance(value, str):
        value = value.strip().lower()
    return value


def _check_public_slug(value: Optional[str]) -> Optional[str]:
    """Reject slugs that would not make a clean public URL."""
    if value is not None and not PUBLIC_SLUG_PATTERN.fullmatch(value):
        raise ValueError(
            'Public slug may only contain lowercase letters, numbers and hyphens, '
            'and cannot start or end with a hyphen'
        )
    return value


class PublicSlugField(BaseModel):
    """Mixin providing a validated, user-chosen public slug."""
    public_slug: str = Field(
        ...,
        min_length=3,
        max_length=100,
        description=PUBLIC_SLUG_DESCRIPTION,
    )

    @field_validator('public_slug', mode='before')
    @classmethod
    def normalize_public_slug(cls, value):
        return _normalize_public_slug(value)

    @field_validator('public_slug')
    @classmethod
    def validate_public_slug(cls, value: str) -> str:
        return _check_public_slug(value)


class GiftCollectionCreate(GiftCollectionBase, PublicSlugField):
    """Schema for a director or super admin creating a collection for a family."""
    family_admin_email: str
    family_admin_first_name: str
    family_admin_last_name: str
    default_collection_id: Optional[UUID] = Field(
        None,
        description="Copy this default gift collection instead of starting from scratch",
    )
    products: Optional[List[GiftCollectionProductInput]] = Field(
        None,
        description="Optional list of gifts to add to the collection",
    )


class GiftCollectionCreateByFamilyAdmin(GiftCollectionBase, PublicSlugField):
    """Schema for a family admin creating their own collection."""
    default_collection_id: Optional[UUID] = Field(
        None,
        description="Copy an applicable default gift collection instead of starting from scratch",
    )
    products: Optional[List[GiftCollectionProductInput]] = Field(
        None,
        description="Optional list of gifts to add to the collection",
    )


class GiftCollectionUpdate(BaseModel):
    """Schema for updating a gift collection."""
    title: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    logo_url: Optional[str] = None
    header_image_url: Optional[str] = None
    primary_color: Optional[str] = Field(None, pattern=r'^#[0-9A-Fa-f]{6}$')
    secondary_color: Optional[str] = Field(None, pattern=r'^#[0-9A-Fa-f]{6}$')
    delivery_address: Optional[DeliveryAddress] = None
    preferred_delivery_location: Optional[PreferredDeliveryLocation] = None
    public_slug: Optional[str] = Field(
        None,
        min_length=3,
        max_length=100,
        description=PUBLIC_SLUG_DESCRIPTION,
    )

    @field_validator('public_slug', mode='before')
    @classmethod
    def normalize_public_slug(cls, value):
        return _normalize_public_slug(value)

    @field_validator('public_slug')
    @classmethod
    def validate_public_slug(cls, value: Optional[str]) -> Optional[str]:
        return _check_public_slug(value)


class GiftInCollection(BaseModel):
    """A gift as it appears in a collection."""
    id: UUID
    name: str
    description: Optional[str]
    details: List[str] = Field(default_factory=list)
    price: float
    images: List[ProductImageResponse] = Field(default_factory=list)
    primary_image_url: Optional[str] = None
    quantity: int
    
    @classmethod
    def from_collection_product(cls, association):
        """Create from a GiftCollectionProduct model."""
        product = association.product
        return cls(
            id=product.id,
            name=product.name,
            description=product.description,
            details=list(product.details or []),
            price=float(product.price),
            images=[ProductImageResponse.model_validate(image) for image in product.images],
            primary_image_url=product.primary_image_url,
            quantity=association.quantity
        )
    
    class Config:
        from_attributes = True


def _unloaded_attrs(obj) -> set:
    """Return unloaded ORM attributes, or an empty set for plain test objects."""
    try:
        return set(sa_inspect(obj).unloaded)
    except Exception:
        return set()


def build_combined_settings(collection) -> CombinedSettingsResponse:
    """Collect director-level and collection-level settings without lazy loading."""

    director_settings = None
    collection_settings = None
    unloaded = _unloaded_attrs(collection)

    if 'director' not in unloaded and getattr(collection, 'director', None):
        director = collection.director
        if (
            'director_settings' not in _unloaded_attrs(director)
            and getattr(director, 'director_settings', None)
        ):
            director_settings = DirectorSettingsResponse.model_validate(
                director.director_settings
            )

    if 'settings' not in unloaded and getattr(collection, 'settings', None):
        collection_settings = GiftCollectionSettingsResponse.model_validate(collection.settings)

    return CombinedSettingsResponse(
        director=director_settings,
        gift_collection=collection_settings,
    )


class GiftCollectionResponse(GiftCollectionBase):
    """Schema for gift collection response."""
    id: UUID
    delivery_address: Optional[DeliveryAddressResponse] = None
    family_admin_id: UUID
    director_id: Optional[UUID] = None
    funeral_home_id: Optional[UUID] = None
    source_default_collection_id: Optional[UUID] = None
    public_slug: str
    status: GiftCollectionStatus
    visit_count: int = 0
    created_at: datetime
    published_at: Optional[datetime] = None
    qr_code_url: Optional[str] = None
    family_admin: Optional[UserRef] = None
    funeral_home: Optional[FuneralHomeRef] = None
    products: List[GiftInCollection] = Field(default_factory=list)
    settings: CombinedSettingsResponse = Field(
        default_factory=lambda: CombinedSettingsResponse(director=None, gift_collection=None)
    )
    
    @field_validator('products', mode='before')
    @classmethod
    def transform_products(cls, value):
        """Transform GiftCollectionProduct objects to GiftInCollection."""
        if not value:
            return []
        
        if value and isinstance(value[0], (dict, GiftInCollection)):
            return value
        
        result = []
        for association in value:
            state = sa_inspect(association)
            if 'product' not in state.unloaded and getattr(association, 'product', None):
                result.append(GiftInCollection.from_collection_product(association))
        return result
    
    @model_validator(mode='before')
    @classmethod
    def build_settings(cls, data):
        """Build combined settings from the gift collection model."""
        if isinstance(data, dict):
            return data
        
        if not hasattr(data, '__dict__'):
            return data
        
        try:
            state = sa_inspect(data)
        except Exception:
            result = {
                key: getattr(data, key)
                for key in data.__dict__
                if not key.startswith('_')
            }
            result['settings'] = build_combined_settings(data)
            if getattr(data, 'family_admin', None):
                result['family_admin'] = UserRef.model_validate(data.family_admin)
            if getattr(data, 'funeral_home', None):
                result['funeral_home'] = FuneralHomeRef.model_validate(data.funeral_home)
            return result
        
        result = {key: getattr(data, key) for key in data.__dict__ if not key.startswith('_')}
        result['settings'] = build_combined_settings(data)
        
        if 'family_admin' not in state.unloaded and getattr(data, 'family_admin', None):
            result['family_admin'] = UserRef.model_validate(data.family_admin)
        if 'funeral_home' not in state.unloaded and getattr(data, 'funeral_home', None):
            result['funeral_home'] = FuneralHomeRef.model_validate(data.funeral_home)
        
        return result
    
    class Config:
        from_attributes = True


class PublicFuneralHomeInfo(BaseModel):
    """Funeral home branding shown on the public page.

    Name and colors come from the funeral home; the logo comes from the
    director's settings, with the funeral home's own logo as a fallback.
    """
    name: str
    logo_url: Optional[str] = None
    primary_color: Optional[str] = None
    secondary_color: Optional[str] = None

    @classmethod
    def from_collection(cls, collection) -> Optional["PublicFuneralHomeInfo"]:
        funeral_home = collection.funeral_home
        if funeral_home is None:
            return None
        director = collection.director
        director_settings = director.director_settings if director is not None else None
        return cls(
            name=funeral_home.name,
            logo_url=(
                (director_settings.logo_url if director_settings else None)
                or funeral_home.logo_url
            ),
            primary_color=funeral_home.primary_color,
            secondary_color=funeral_home.secondary_color,
        )


class GiftCollectionPublicResponse(BaseModel):
    """Public gift collection response (no sensitive data)."""
    id: UUID
    title: Optional[str]
    description: Optional[str]
    funeral_home: Optional[PublicFuneralHomeInfo] = None
    customization: GiftCollectionCustomization
    products: List[GiftInCollection]
    qr_code_url: Optional[str] = None
    settings: CombinedSettingsResponse = Field(
        default_factory=lambda: CombinedSettingsResponse(director=None, gift_collection=None)
    )


class AddGiftsRequest(BaseModel):
    """Schema for adding a gift to a collection."""
    product_id: UUID
    quantity: int = Field(default=1, ge=1)


class AddGiftsListRequest(BaseModel):
    """Schema for adding multiple gifts to a collection."""
    products: List[AddGiftsRequest]


class UpdateGiftCollectionProductsRequest(BaseModel):
    """Schema for replacing all gifts in a collection."""
    products: List[GiftCollectionProductInput]
