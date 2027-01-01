import secrets
import string
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import selectinload
from uuid import UUID
from typing import Optional, List, Any

from app.models.gift_collection import (
    GiftCollection,
    GiftCollectionProduct,
    GiftCollectionStatus,
    default_preferred_delivery_location,
)
from app.models.funeral_home import FuneralHome
from app.models.product import Product
from app.models.user import User
from app.core.exceptions import (
    NotFoundException,
    ConflictError,
    PermissionDenied,
    ValidationError,
)
from app.schemas.gift_collection import (
    PUBLIC_SLUG_MAX_LENGTH,
    PUBLIC_SLUG_MIN_LENGTH,
    public_slug_from_title,
)
from app.services.foveo_outbound_service import FoveoOutboundService
from app.services.product_service import ProductService

MAX_PUBLISHED_PER_DIRECTOR = 50
_SLUG_ALPHABET = string.ascii_lowercase + string.digits


class GiftCollectionService:
    """Service for gift collection operations."""
    
    def __init__(self, db: AsyncSession):
        self.db = db
    
    async def is_slug_available(self, public_slug: str) -> bool:
        """Check whether a public slug is not taken by any collection."""
        result = await self.db.execute(
            select(GiftCollection.id).where(GiftCollection.public_slug == public_slug)
        )
        return result.scalar_one_or_none() is None
    
    async def _assert_slug_available(self, public_slug: str) -> None:
        """Raise a conflict when the requested public slug is already taken."""
        if not await self.is_slug_available(public_slug):
            raise ConflictError(
                "This public slug is already taken. Please choose another one."
            )
    
    def _default_options(self, load_products: bool = False) -> list:
        """Eager-load options shared by every read path."""
        options = [
            selectinload(GiftCollection.settings),
            selectinload(GiftCollection.funeral_home),
            selectinload(GiftCollection.family_admin),
            selectinload(GiftCollection.director).selectinload(User.director_settings),
        ]
        if load_products:
            options.append(
                selectinload(GiftCollection.products).selectinload(GiftCollectionProduct.product)
            )
        return options
    
    async def get_by_id(
        self,
        gift_collection_id: UUID,
        load_products: bool = False
    ) -> Optional[GiftCollection]:
        """Get gift collection by ID."""
        query = (
            select(GiftCollection)
            .where(GiftCollection.id == gift_collection_id)
            .options(*self._default_options(load_products))
        )
        
        result = await self.db.execute(query)
        return result.scalar_one_or_none()
    
    async def get_by_slug(
        self,
        public_slug: str,
        load_products: bool = False
    ) -> Optional[GiftCollection]:
        """Get gift collection by public slug."""
        query = (
            select(GiftCollection)
            .where(GiftCollection.public_slug == public_slug)
            .options(*self._default_options(load_products))
        )
        
        result = await self.db.execute(query)
        return result.scalar_one_or_none()
    
    async def increment_visit_count(self, gift_collection_id: UUID) -> None:
        """Atomically count one more visit to the public page."""
        await self.db.execute(
            update(GiftCollection)
            .where(GiftCollection.id == gift_collection_id)
            .values(visit_count=GiftCollection.visit_count + 1)
        )

    async def get_published_by_family_admin(self, family_admin_id: UUID) -> Optional[GiftCollection]:
        """Get the published collection for a family admin."""
        result = await self.db.execute(
            select(GiftCollection).where(
                GiftCollection.family_admin_id == family_admin_id,
                GiftCollection.status == GiftCollectionStatus.PUBLISHED.value
            )
        )
        return result.scalar_one_or_none()
    
    async def get_family_admin_collections(
        self,
        family_admin_id: UUID,
        load_products: bool = False
    ) -> List[GiftCollection]:
        """Get all collections owned by a family admin."""
        query = (
            select(GiftCollection)
            .where(GiftCollection.family_admin_id == family_admin_id)
            .order_by(GiftCollection.created_at.desc())
            .options(*self._default_options(load_products))
        )
        
        result = await self.db.execute(query)
        return list(result.scalars().all())
    
    async def get_director_collections(
        self,
        director_id: UUID,
        load_products: bool = False
    ) -> List[GiftCollection]:
        """Get all collections overseen by a director."""
        query = (
            select(GiftCollection)
            .where(GiftCollection.director_id == director_id)
            .order_by(GiftCollection.created_at.desc())
            .options(*self._default_options(load_products))
        )
        
        result = await self.db.execute(query)
        return list(result.scalars().all())
    
    async def list_collections(
        self,
        funeral_home_id: Optional[UUID] = None,
        director_id: Optional[UUID] = None,
        family_admin_id: Optional[UUID] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
        offset: int = 0,
        limit: int = 20,
        load_products: bool = True,
    ) -> tuple[List[GiftCollection], int]:
        """List collections with filters, returning the page and the total count."""
        filters = []
        
        if funeral_home_id is not None:
            filters.append(GiftCollection.funeral_home_id == funeral_home_id)
        if director_id is not None:
            filters.append(GiftCollection.director_id == director_id)
        if family_admin_id is not None:
            filters.append(GiftCollection.family_admin_id == family_admin_id)
        if status is not None:
            filters.append(GiftCollection.status == status)
        if search:
            pattern = f"%{search}%"
            filters.append(
                or_(
                    GiftCollection.title.ilike(pattern),
                    GiftCollection.description.ilike(pattern),
                    GiftCollection.public_slug.ilike(pattern),
                )
            )
        
        count_query = select(func.count()).select_from(GiftCollection)
        if filters:
            count_query = count_query.where(*filters)
        total = (await self.db.execute(count_query)).scalar() or 0
        
        query = select(GiftCollection).options(*self._default_options(load_products))
        if filters:
            query = query.where(*filters)
        query = query.order_by(GiftCollection.created_at.desc()).offset(offset).limit(limit)
        
        result = await self.db.execute(query)
        return list(result.scalars().all()), total
    
    async def count_by_director(
        self,
        director_id: UUID,
        status: Optional[str] = None,
    ) -> int:
        """Count collections overseen by a director, optionally by status."""
        filters = [GiftCollection.director_id == director_id]
        if status is not None:
            filters.append(GiftCollection.status == status)
        result = await self.db.execute(
            select(func.count()).select_from(GiftCollection).where(*filters)
        )
        return result.scalar() or 0

    async def get_by_foveo_stream_id(self, foveo_stream_id: int) -> Optional[GiftCollection]:
        """Get the collection created for a Foveo stream, if any."""
        result = await self.db.execute(
            select(GiftCollection).where(GiftCollection.foveo_stream_id == foveo_stream_id)
        )
        return result.scalar_one_or_none()

    async def assert_director_capacity(
        self,
        director_id: UUID,
        *,
        published: bool = True,
        enforce_director_limits: bool = True,
    ) -> None:
        """
        Raise ConflictError when a director cannot take one more collection.

        Limits apply to published collections only. Super admins skip these
        caps; main directors are already exempt inside the limit checks.
        """
        if not enforce_director_limits:
            return
        if published:
            await self._assert_director_published_limit(director_id)

    async def generate_unique_public_slug(
        self,
        length: int = 10,
        attempts: int = 10,
        *,
        from_title: Optional[str] = None,
    ) -> str:
        """
        Generate an unused public slug.

        When ``from_title`` is set, prefers a lowercase slug derived from that
        title. If that slug is taken, appends a hyphen and one random character
        (e.g. ``jordan-river-x``). Falls back to a fully random slug when the
        title cannot produce a valid base.
        """
        base = public_slug_from_title(from_title) if from_title else None
        if base is not None:
            if await self.is_slug_available(base):
                return base
            # Leave room for "-x" within the max length.
            suffix_base = public_slug_from_title(
                from_title,
                max_length=PUBLIC_SLUG_MAX_LENGTH - 2,
            )
            if suffix_base is not None:
                for _ in range(attempts):
                    candidate = f"{suffix_base}-{secrets.choice(_SLUG_ALPHABET)}"
                    if await self.is_slug_available(candidate):
                        return candidate

        length = max(length, PUBLIC_SLUG_MIN_LENGTH)
        for _ in range(attempts):
            candidate = "".join(secrets.choice(_SLUG_ALPHABET) for _ in range(length))
            if await self.is_slug_available(candidate):
                return candidate
        raise ConflictError("Could not generate a unique public slug")

    async def is_main_director(self, director_id: UUID) -> bool:
        """True when the user is the main director of a funeral home."""
        result = await self.db.execute(
            select(FuneralHome.id).where(FuneralHome.director_id == director_id).limit(1)
        )
        return result.first() is not None

    async def _assert_director_published_limit(self, director_id: UUID) -> None:
        """Main directors are exempt from the per-director published caps."""
        if await self.is_main_director(director_id):
            return
        published = await self.count_by_director(
            director_id, status=GiftCollectionStatus.PUBLISHED.value
        )
        if published >= MAX_PUBLISHED_PER_DIRECTOR:
            raise ConflictError(
                f"A director can have at most {MAX_PUBLISHED_PER_DIRECTOR} published gift collections"
            )

    async def create(
        self,
        family_admin_id: UUID,
        public_slug: str,
        director_id: Optional[UUID] = None,
        funeral_home_id: Optional[UUID] = None,
        source_default_collection_id: Optional[UUID] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        logo_url: Optional[str] = None,
        header_image_url: Optional[str] = None,
        primary_color: Optional[str] = None,
        secondary_color: Optional[str] = None,
        delivery_address: Optional[dict] = None,
        preferred_delivery_location: Optional[str] = None,
        enforce_director_limits: bool = True,
    ) -> GiftCollection:
        """Create a new gift collection with a user-chosen public slug."""
        if director_id and enforce_director_limits:
            await self._assert_director_published_limit(director_id)
        await self._assert_slug_available(public_slug)

        if preferred_delivery_location is None:
            family = await self.db.get(User, family_admin_id)
            preferred_delivery_location = default_preferred_delivery_location(
                getattr(family, "address", None) if family else None
            )
        
        collection = GiftCollection(
            family_admin_id=family_admin_id,
            director_id=director_id,
            funeral_home_id=funeral_home_id,
            source_default_collection_id=source_default_collection_id,
            public_slug=public_slug,
            status=GiftCollectionStatus.PUBLISHED.value,
            published_at=datetime.utcnow(),
            title=title,
            description=description,
            logo_url=logo_url,
            header_image_url=header_image_url,
            primary_color=primary_color,
            secondary_color=secondary_color,
            delivery_address=delivery_address,
            preferred_delivery_location=preferred_delivery_location,
        )
        
        self.db.add(collection)
        await self.db.flush()
        await self.db.refresh(collection)
        
        return collection

    async def create_from_default_collection(
        self,
        family_admin_id: UUID,
        public_slug: str,
        director_id: Optional[UUID],
        default_collection_data: dict,
        overrides: dict,
        override_fields: set[str],
        funeral_home_id: Optional[UUID] = None,
        source_default_collection_id: Optional[UUID] = None,
        enforce_director_limits: bool = True,
    ) -> GiftCollection:
        """Create a collection by copying a default collection and applying overrides."""

        final_payload = {
            "title": self._pick_value("title", default_collection_data, overrides, override_fields),
            "description": self._pick_value("description", default_collection_data, overrides, override_fields),
            "logo_url": self._pick_value("logo_url", default_collection_data, overrides, override_fields),
            "header_image_url": self._pick_value("header_image_url", default_collection_data, overrides, override_fields),
            "primary_color": self._pick_value("primary_color", default_collection_data, overrides, override_fields),
            "secondary_color": self._pick_value("secondary_color", default_collection_data, overrides, override_fields),
            "delivery_address": self._pick_value("delivery_address", default_collection_data, overrides, override_fields),
            "preferred_delivery_location": self._pick_value(
                "preferred_delivery_location",
                default_collection_data,
                overrides,
                override_fields,
            ),
            "products": self._pick_value("products", default_collection_data, overrides, override_fields) or [],
        }

        return await self._create_from_payload(
            family_admin_id=family_admin_id,
            public_slug=public_slug,
            director_id=director_id,
            funeral_home_id=funeral_home_id,
            source_default_collection_id=source_default_collection_id,
            payload=final_payload,
            enforce_director_limits=enforce_director_limits,
        )
    
    async def update(
        self,
        gift_collection_id: UUID,
        title: Optional[str] = None,
        description: Optional[str] = None,
        logo_url: Optional[str] = None,
        header_image_url: Optional[str] = None,
        primary_color: Optional[str] = None,
        secondary_color: Optional[str] = None,
        delivery_address: Optional[dict] = None,
        public_slug: Optional[str] = None,
        preferred_delivery_location: Optional[str] = None,
        preferred_delivery_location_set: bool = False,
    ) -> GiftCollection:
        """Update a gift collection."""
        collection = await self.get_by_id(gift_collection_id)
        
        if not collection:
            raise NotFoundException("Gift collection not found")
        
        if public_slug is not None and public_slug != collection.public_slug:
            await self._assert_slug_available(public_slug)
            collection.public_slug = public_slug
        if title is not None:
            collection.title = title
        if description is not None:
            collection.description = description
        if logo_url is not None:
            collection.logo_url = logo_url
        if header_image_url is not None:
            collection.header_image_url = header_image_url
        if primary_color is not None:
            collection.primary_color = primary_color
        if secondary_color is not None:
            collection.secondary_color = secondary_color
        if delivery_address is not None:
            collection.delivery_address = delivery_address
        if preferred_delivery_location_set:
            collection.preferred_delivery_location = preferred_delivery_location
        
        await self.db.flush()
        await self.db.refresh(collection)
        
        return collection
    
    async def publish(
        self,
        gift_collection_id: UUID,
        family_admin_id: UUID,
        *,
        enforce_director_limits: bool = True,
    ) -> GiftCollection:
        """
        Publish a gift collection.
        Enforces the rule: one published collection per family admin.
        """
        collection = await self.get_by_id(gift_collection_id)
        
        if not collection:
            raise NotFoundException("Gift collection not found")
        
        if collection.family_admin_id != family_admin_id:
            raise PermissionDenied("You can only publish your own gift collections")
        
        if collection.status == GiftCollectionStatus.PUBLISHED.value:
            raise ConflictError("Gift collection is already published")
        
        existing_published = await self.get_published_by_family_admin(family_admin_id)
        if existing_published and existing_published.id != gift_collection_id:
            raise ConflictError(
                "You already have a published gift collection. "
                "Please unpublish it before publishing another."
            )

        if collection.director_id and enforce_director_limits:
            await self._assert_director_published_limit(collection.director_id)
        
        was_inactive = collection.status != GiftCollectionStatus.PUBLISHED.value
        collection.status = GiftCollectionStatus.PUBLISHED.value
        collection.published_at = datetime.utcnow()
        
        await self.db.flush()
        if was_inactive:
            await FoveoOutboundService(self.db).record_collection_active(collection)
        await self.db.refresh(collection)
        
        return collection

    async def activate_for_foveo(
        self,
        gift_collection_id: UUID,
        *,
        foveo_stream_id: Optional[int] = None,
    ) -> tuple[GiftCollection, bool]:
        """
        Republish a Foveo-linked collection, keeping the same id.

        Returns ``(collection, changed)``. Already-published collections are
        left unchanged and do not emit another ``collection.active`` event.
        """
        collection = await self.get_by_id(gift_collection_id)
        if not collection:
            raise NotFoundException(
                "Gift collection not found. Sync the stream again to create a new collection."
            )
        if collection.foveo_stream_id is None:
            raise ValidationError("This collection is not linked to a Foveo stream")
        if (
            foveo_stream_id is not None
            and collection.foveo_stream_id != foveo_stream_id
        ):
            raise ConflictError(
                "zendora_collection_id does not belong to this foveo_stream_id"
            )
        if collection.status == GiftCollectionStatus.PUBLISHED.value:
            return collection, False

        published = await self.publish(
            gift_collection_id,
            collection.family_admin_id,
            enforce_director_limits=True,
        )
        return published, True

    async def deactivate(self, gift_collection_id: UUID) -> GiftCollection:
        """Unpublish a gift collection so its public page is no longer available."""
        collection = await self.get_by_id(gift_collection_id)

        if not collection:
            raise NotFoundException("Gift collection not found")

        if collection.status != GiftCollectionStatus.PUBLISHED.value:
            return collection

        collection.status = GiftCollectionStatus.DRAFT.value
        await self.db.flush()
        await FoveoOutboundService(self.db).record_collection_inactive(collection)
        await self.db.refresh(collection)
        return collection
    
    async def add_product(
        self,
        gift_collection_id: UUID,
        product_id: UUID,
        quantity: int = 1
    ) -> GiftCollectionProduct:
        """Add a gift to a collection."""
        collection = await self.get_by_id(gift_collection_id)
        if not collection:
            raise NotFoundException("Gift collection not found")
        
        result = await self.db.execute(
            select(Product).where(Product.id == product_id, Product.is_active == True)
        )
        product = result.scalar_one_or_none()
        if not product or not ProductService.is_available_to_funeral_home(
            product, collection.funeral_home_id
        ):
            raise NotFoundException("Gift not found or inactive")
        
        result = await self.db.execute(
            select(GiftCollectionProduct).where(
                GiftCollectionProduct.gift_collection_id == gift_collection_id,
                GiftCollectionProduct.product_id == product_id
            )
        )
        existing = result.scalar_one_or_none()
        
        if existing:
            existing.quantity = quantity
            await self.db.flush()
            await self.db.refresh(existing)
            return existing
        
        association = GiftCollectionProduct(
            gift_collection_id=gift_collection_id,
            product_id=product_id,
            quantity=quantity
        )
        
        self.db.add(association)
        await self.db.flush()
        await self.db.refresh(association)
        
        return association
    
    async def remove_product(
        self,
        gift_collection_id: UUID,
        product_id: UUID
    ) -> None:
        """Remove a gift from a collection."""
        result = await self.db.execute(
            select(GiftCollectionProduct).where(
                GiftCollectionProduct.gift_collection_id == gift_collection_id,
                GiftCollectionProduct.product_id == product_id
            )
        )
        association = result.scalar_one_or_none()
        
        if not association:
            raise NotFoundException("Gift not in collection")
        
        await self.db.delete(association)
        await self.db.flush()
    
    async def create_with_products(
        self,
        family_admin_id: UUID,
        public_slug: str,
        director_id: Optional[UUID],
        products: List[dict],
        funeral_home_id: Optional[UUID] = None,
        source_default_collection_id: Optional[UUID] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        logo_url: Optional[str] = None,
        header_image_url: Optional[str] = None,
        primary_color: Optional[str] = None,
        secondary_color: Optional[str] = None,
        delivery_address: Optional[dict] = None,
        preferred_delivery_location: Optional[str] = None,
        enforce_director_limits: bool = True,
    ) -> GiftCollection:
        """Create a new collection and add gifts in one operation."""
        collection = await self.create(
            family_admin_id=family_admin_id,
            public_slug=public_slug,
            director_id=director_id,
            funeral_home_id=funeral_home_id,
            source_default_collection_id=source_default_collection_id,
            title=title,
            description=description,
            logo_url=logo_url,
            header_image_url=header_image_url,
            primary_color=primary_color,
            secondary_color=secondary_color,
            delivery_address=delivery_address,
            preferred_delivery_location=preferred_delivery_location,
            enforce_director_limits=enforce_director_limits,
        )
        
        if products:
            await self._validate_products(products, funeral_home_id=funeral_home_id)
            
            for product_data in products:
                self.db.add(
                    GiftCollectionProduct(
                        gift_collection_id=collection.id,
                        product_id=product_data["product_id"],
                        quantity=product_data.get("quantity", 1)
                    )
                )
            
            await self.db.flush()
            await self.db.refresh(collection, attribute_names=["products"])
        
        return collection

    async def _validate_products(
        self,
        products: List[dict],
        funeral_home_id: Optional[UUID] = None,
        *,
        global_only: bool = False,
    ) -> None:
        """Ensure every referenced gift exists, is active, and is in catalog scope."""
        product_ids = [product["product_id"] for product in products]
        result = await self.db.execute(
            select(Product).where(
                Product.id.in_(product_ids),
                Product.is_active == True
            )
        )
        existing_products = list(result.scalars().all())
        
        if len(existing_products) != len(set(product_ids)):
            raise NotFoundException("One or more gifts not found or inactive")

        for product in existing_products:
            if not ProductService.is_available_to_funeral_home(
                product,
                funeral_home_id,
                global_only=global_only,
            ):
                raise NotFoundException("One or more gifts not found or inactive")

    async def _create_from_payload(
        self,
        family_admin_id: UUID,
        public_slug: str,
        director_id: Optional[UUID],
        payload: dict[str, Any],
        funeral_home_id: Optional[UUID] = None,
        source_default_collection_id: Optional[UUID] = None,
        enforce_director_limits: bool = True,
    ) -> GiftCollection:
        """Create a collection from a prepared payload."""

        products = payload.get("products") or []

        if products:
            return await self.create_with_products(
                family_admin_id=family_admin_id,
                public_slug=public_slug,
                director_id=director_id,
                funeral_home_id=funeral_home_id,
                source_default_collection_id=source_default_collection_id,
                products=products,
                title=payload.get("title"),
                description=payload.get("description"),
                logo_url=payload.get("logo_url"),
                header_image_url=payload.get("header_image_url"),
                primary_color=payload.get("primary_color"),
                secondary_color=payload.get("secondary_color"),
                delivery_address=payload.get("delivery_address"),
                preferred_delivery_location=payload.get(
                    "preferred_delivery_location"
                ),
                enforce_director_limits=enforce_director_limits,
            )

        return await self.create(
            family_admin_id=family_admin_id,
            public_slug=public_slug,
            director_id=director_id,
            funeral_home_id=funeral_home_id,
            source_default_collection_id=source_default_collection_id,
            title=payload.get("title"),
            description=payload.get("description"),
            logo_url=payload.get("logo_url"),
            header_image_url=payload.get("header_image_url"),
            primary_color=payload.get("primary_color"),
            secondary_color=payload.get("secondary_color"),
            delivery_address=payload.get("delivery_address"),
            preferred_delivery_location=payload.get("preferred_delivery_location"),
            enforce_director_limits=enforce_director_limits,
        )

    @staticmethod
    def _pick_value(
        field_name: str,
        default_collection_data: dict,
        overrides: dict,
        override_fields: set[str],
    ):
        """Resolve a field from request overrides first, then default collection values."""

        if field_name in override_fields:
            return overrides.get(field_name)

        return default_collection_data.get(field_name)
    
    async def update_products(
        self,
        gift_collection_id: UUID,
        products: List[dict]
    ) -> GiftCollection:
        """Replace all gifts in a collection."""
        collection = await self.get_by_id(gift_collection_id)
        
        if not collection:
            raise NotFoundException("Gift collection not found")
        
        result = await self.db.execute(
            select(GiftCollectionProduct).where(
                GiftCollectionProduct.gift_collection_id == gift_collection_id
            )
        )
        for association in result.scalars().all():
            await self.db.delete(association)
        
        if products:
            await self._validate_products(
                products, funeral_home_id=collection.funeral_home_id
            )
            
            for product_data in products:
                self.db.add(
                    GiftCollectionProduct(
                        gift_collection_id=gift_collection_id,
                        product_id=product_data["product_id"],
                        quantity=product_data.get("quantity", 1)
                    )
                )
        
        await self.db.flush()
        await self.db.refresh(collection, attribute_names=["products"])
        
        return collection
    
    async def delete(self, gift_collection_id: UUID) -> None:
        """Delete a gift collection."""
        collection = await self.get_by_id(gift_collection_id)
        
        if not collection:
            raise NotFoundException("Gift collection not found")

        await FoveoOutboundService(self.db).record_collection_deleted(collection)
        await self.db.delete(collection)
        await self.db.flush()
    
    async def get_all(self, load_products: bool = False) -> List[GiftCollection]:
        """Get all gift collections (super admin only)."""
        query = (
            select(GiftCollection)
            .order_by(GiftCollection.created_at.desc())
            .options(*self._default_options(load_products))
        )
        
        result = await self.db.execute(query)
        return list(result.scalars().all())
