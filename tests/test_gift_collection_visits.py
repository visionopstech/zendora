import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.api import wishlist_public
from app.models.gift_collection import GiftCollectionStatus
from app.schemas.gift_collection import GiftCollectionResponse


def make_collection(**kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        family_admin_id=kwargs.get("family_admin_id", uuid4()),
        director_id=kwargs.get("director_id"),
        funeral_home_id=kwargs.get("funeral_home_id"),
        source_default_collection_id=None,
        public_slug=kwargs.get("public_slug", "test-slug"),
        status=kwargs.get("status", GiftCollectionStatus.PUBLISHED.value),
        visit_count=kwargs.get("visit_count", 0),
        title="Memorial collection",
        description=None,
        logo_url=None,
        header_image_url=kwargs.get("header_image_url"),
        primary_color=None,
        secondary_color=None,
        delivery_address=None,
        created_at=datetime.utcnow(),
        published_at=datetime.utcnow(),
        products=[],
        settings=kwargs.get("settings"),
        family_admin=None,
        funeral_home=None,
        director=None,
    )


def make_collection_settings(**kwargs):
    collection_id = kwargs.get("gift_collection_id", uuid4())
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        gift_collection_id=collection_id,
        banner_image_url=kwargs.get("banner_image_url"),
        custom_message=kwargs.get("custom_message"),
        created_at=kwargs.get("created_at", datetime.utcnow()),
        updated_at=kwargs.get("updated_at"),
    )


def make_director_settings(**kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        director_id=kwargs.get("director_id", uuid4()),
        logo_url=kwargs.get("logo_url"),
        banner_image_url=kwargs.get("banner_image_url"),
        custom_message=kwargs.get("custom_message"),
        created_at=kwargs.get("created_at", datetime.utcnow()),
        updated_at=kwargs.get("updated_at"),
    )


@pytest.mark.asyncio
async def test_public_page_visit_increments_counter():
    collection = make_collection()
    db = AsyncMock()

    with patch.object(wishlist_public, "GiftCollectionService") as service_cls:
        service = service_cls.return_value
        service.get_by_slug = AsyncMock(return_value=collection)
        service.increment_visit_count = AsyncMock()

        response = await wishlist_public.get_public_gift_collection(
            public_slug=collection.public_slug, db=db
        )

    service.increment_visit_count.assert_awaited_once_with(collection.id)
    db.commit.assert_awaited_once()
    assert response.id == collection.id


@pytest.mark.asyncio
async def test_draft_or_missing_collection_does_not_count_visits():
    draft = make_collection(status=GiftCollectionStatus.DRAFT.value)
    db = AsyncMock()

    with patch.object(wishlist_public, "GiftCollectionService") as service_cls:
        service = service_cls.return_value
        service.get_by_slug = AsyncMock(return_value=draft)
        service.increment_visit_count = AsyncMock()

        with pytest.raises(HTTPException) as exc_info:
            await wishlist_public.get_public_gift_collection(
                public_slug=draft.public_slug, db=db
            )

    assert exc_info.value.status_code == 404
    service.increment_visit_count.assert_not_awaited()
    db.commit.assert_not_awaited()


async def fetch_public(collection):
    with patch.object(wishlist_public, "GiftCollectionService") as service_cls:
        service = service_cls.return_value
        service.get_by_slug = AsyncMock(return_value=collection)
        service.increment_visit_count = AsyncMock()
        return await wishlist_public.get_public_gift_collection(
            public_slug=collection.public_slug, db=AsyncMock()
        )


@pytest.mark.asyncio
async def test_public_page_includes_funeral_home_branding():
    collection = make_collection()
    collection.funeral_home = SimpleNamespace(
        name="Oak Grove",
        logo_url="https://fh/logo.png",
        primary_color="#112233",
        secondary_color="#445566",
    )
    collection.director = SimpleNamespace(
        director_settings=make_director_settings(logo_url="https://director/logo.png")
    )

    response = await fetch_public(collection)

    assert response.funeral_home.name == "Oak Grove"
    assert response.funeral_home.logo_url == "https://director/logo.png"
    assert response.funeral_home.primary_color == "#112233"
    assert response.funeral_home.secondary_color == "#445566"


@pytest.mark.asyncio
async def test_public_page_falls_back_to_funeral_home_logo_without_director_settings():
    collection = make_collection()
    collection.funeral_home = SimpleNamespace(
        name="Oak Grove",
        logo_url="https://fh/logo.png",
        primary_color="#4B2A3D",
        secondary_color="#D5C9C0",
    )
    collection.director = SimpleNamespace(director_settings=None)

    response = await fetch_public(collection)

    assert response.funeral_home.name == "Oak Grove"
    assert response.funeral_home.logo_url == "https://fh/logo.png"
    assert response.funeral_home.primary_color == "#4B2A3D"
    assert response.funeral_home.secondary_color == "#D5C9C0"


@pytest.mark.asyncio
async def test_public_page_without_funeral_home_has_no_branding():
    response = await fetch_public(make_collection())
    assert response.funeral_home is None


def test_visit_count_exposed_in_authenticated_response():
    collection = make_collection(visit_count=42)
    response = GiftCollectionResponse.model_validate(collection)
    assert response.visit_count == 42


@pytest.mark.asyncio
async def test_public_page_returns_selected_collection_banner():
    collection = make_collection()
    collection.settings = make_collection_settings(
        gift_collection_id=collection.id,
        banner_image_url="https://cdn.example/selected-banner.jpg",
    )

    response = await fetch_public(collection)

    assert response.settings.gift_collection is not None
    assert (
        response.settings.gift_collection.banner_image_url
        == "https://cdn.example/selected-banner.jpg"
    )
    assert response.customization.header_image_url is None


@pytest.mark.asyncio
async def test_public_page_without_banner_returns_empty_settings():
    response = await fetch_public(make_collection())

    assert response.settings.gift_collection is None
    assert response.customization.header_image_url is None


def test_authenticated_collection_response_includes_selected_banner():
    collection = make_collection()
    collection.settings = make_collection_settings(
        gift_collection_id=collection.id,
        banner_image_url="/uploads/custom-banner.jpg",
    )

    response = GiftCollectionResponse.model_validate(collection)

    assert response.settings.gift_collection is not None
    assert response.settings.gift_collection.banner_image_url == "/uploads/custom-banner.jpg"
