import os
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.api import directors as directors_api
from app.api import funeral_homes as funeral_homes_api
from app.api import users as users_api
from app.core.exceptions import PermissionDenied
from app.dependencies.auth import require_super_admin_or_funeral_home_admin
from app.models.user import UserRole
from app.schemas.user import DirectorCreate, DirectorManagementUpdate


def make_home(**kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        name=kwargs.get("name", "Chapel"),
        description=None,
        email="chapel@example.com",
        phone=None,
        address=None,
        logo_url=None,
        director_id=kwargs.get("director_id"),
        director=kwargs.get("director"),
        members=[],
        is_active=True,
        profit_percentage=Decimal("10.00"),
        created_at=datetime.utcnow(),
        updated_at=None,
    )


def make_user(role=UserRole.DIRECTOR, **kwargs):
    user_id = kwargs.get("id", uuid4())
    home = kwargs.get("funeral_home")
    return SimpleNamespace(
        id=user_id,
        role=role.value,
        funeral_home_id=kwargs.get("funeral_home_id"),
        funeral_home=home,
        directed_funeral_home=kwargs.get("directed_funeral_home"),
        email=kwargs.get("email", "director@example.com"),
        first_name=kwargs.get("first_name", "Dana"),
        last_name=kwargs.get("last_name", "Director"),
        is_active=kwargs.get("is_active", True),
        director_id=None,
        vendor_id=None,
        deceased_first_name=None,
        deceased_last_name=None,
        created_at=datetime.utcnow(),
    )


def make_main_director():
    home_id = uuid4()
    user_id = uuid4()
    home = make_home(id=home_id, director_id=user_id)
    user = make_user(id=user_id, funeral_home_id=home_id, funeral_home=home)
    home.director = user
    return user, home


@pytest.mark.asyncio
async def test_regular_director_fails_funeral_home_admin_dependency():
    main, home = make_main_director()
    regular = make_user(
        funeral_home_id=home.id,
        funeral_home=home,
    )

    with pytest.raises(PermissionDenied):
        await require_super_admin_or_funeral_home_admin(regular)

    assert await require_super_admin_or_funeral_home_admin(main) is main


@pytest.mark.asyncio
async def test_funeral_home_admin_lists_only_home_directors(monkeypatch):
    main, home = make_main_director()
    other = make_user(funeral_home_id=home.id, funeral_home=home)
    service = SimpleNamespace(get_all=AsyncMock(return_value=([main, other], 2)))
    monkeypatch.setattr(directors_api, "UserManagementService", lambda _db: service)
    pagination = SimpleNamespace(page=1, page_size=20, offset=0, limit=20)

    response = await directors_api.list_directors(
        funeral_home_id=uuid4(),
        include_inactive=True,
        search=None,
        pagination=pagination,
        db=SimpleNamespace(),
        current_user=main,
    )

    assert response.total == 2
    assert service.get_all.await_args.kwargs["role"] == UserRole.DIRECTOR
    assert service.get_all.await_args.kwargs["funeral_home_id"] == home.id


@pytest.mark.asyncio
async def test_funeral_home_admin_creates_director_in_own_home(monkeypatch):
    main, home = make_main_director()
    created = make_user(
        email="new@example.com",
        funeral_home_id=home.id,
        funeral_home=home,
    )
    service = SimpleNamespace(create=AsyncMock(return_value=created))
    monkeypatch.setattr(directors_api, "UserManagementService", lambda _db: service)
    db = SimpleNamespace(commit=AsyncMock())

    response = await directors_api.create_director(
        payload=DirectorCreate(
            email=created.email,
            password="new-password",
        ),
        background_tasks=BackgroundTasks(),
        db=db,
        current_user=main,
    )

    assert response.email == created.email
    assert service.create.await_args.kwargs["role"] == UserRole.DIRECTOR
    assert service.create.await_args.kwargs["funeral_home_id"] == home.id
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_funeral_home_admin_updates_home_director(monkeypatch):
    main, home = make_main_director()
    target = make_user(funeral_home_id=home.id, funeral_home=home)
    updated = make_user(
        id=target.id,
        email="updated@example.com",
        first_name="Updated",
        funeral_home_id=home.id,
        funeral_home=home,
    )
    service = SimpleNamespace(
        get_by_id=AsyncMock(return_value=target),
        update=AsyncMock(return_value=updated),
    )
    monkeypatch.setattr(directors_api, "UserManagementService", lambda _db: service)
    db = SimpleNamespace(commit=AsyncMock())

    response = await directors_api.update_director(
        user_id=target.id,
        payload=DirectorManagementUpdate(
            email=updated.email,
            first_name=updated.first_name,
        ),
        db=db,
        current_user=main,
    )

    assert response.email == updated.email
    assert service.update.await_args.kwargs["email"] == updated.email
    db.commit.assert_awaited_once()


def test_funeral_home_admin_cannot_manage_other_home_director():
    main, _home = make_main_director()
    other = make_user(funeral_home_id=uuid4())

    with pytest.raises(PermissionDenied):
        directors_api._assert_can_manage_director(main, other)


@pytest.mark.asyncio
async def test_regular_director_cannot_list_directors_through_users_api():
    _main, home = make_main_director()
    regular = make_user(funeral_home_id=home.id, funeral_home=home)

    with pytest.raises(HTTPException) as exc:
        await users_api.list_users(
            role=UserRole.DIRECTOR,
            funeral_home_id=None,
            unassigned=None,
            search=None,
            include_inactive=False,
            pagination=SimpleNamespace(page=1, page_size=20, offset=0, limit=20),
            db=SimpleNamespace(),
            current_user=regular,
        )

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_funeral_home_response_redacts_directors_for_regular_director():
    main, home = make_main_director()
    regular = make_user(funeral_home_id=home.id, funeral_home=home)
    service = SimpleNamespace(
        list_directors=AsyncMock(return_value=[main, regular]),
        count_families=AsyncMock(return_value=3),
    )

    response = await funeral_homes_api._build_response(service, home, regular)

    assert response.director_id is None
    assert response.director is None
    assert response.directors == []
    service.list_directors.assert_not_awaited()
