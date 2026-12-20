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

from app.api import funeral_homes as funeral_homes_api
from app.core.exceptions import ConflictError, PermissionDenied, ValidationError
from app.models.funeral_home import DEFAULT_PRIMARY_COLOR, DEFAULT_SECONDARY_COLOR
from app.models.user import UserRole
from app.schemas.funeral_home import (
    AssignDirectorRequest,
    FuneralHomeCreate,
    FuneralHomeUpdate,
    SetMainDirectorRequest,
)
from app.services.funeral_home_service import FuneralHomeService


def make_user(role: UserRole, **kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        role=role.value,
        funeral_home_id=kwargs.get("funeral_home_id"),
        director_id=kwargs.get("director_id"),
        email=kwargs.get("email", "user@example.com"),
        first_name=kwargs.get("first_name", "Test"),
        last_name=kwargs.get("last_name", "User"),
        funeral_home=kwargs.get("funeral_home"),
        directed_funeral_home=kwargs.get("directed_funeral_home"),
    )


def make_funeral_home(**kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        name=kwargs.get("name", "Riverside Chapel"),
        description=kwargs.get("description"),
        email=kwargs.get("email", "chapel@example.com"),
        phone=kwargs.get("phone"),
        address=kwargs.get("address"),
        logo_url=kwargs.get("logo_url"),
        primary_color=kwargs.get("primary_color", "#4B2A3D"),
        secondary_color=kwargs.get("secondary_color", "#D5C9C0"),
        director_id=kwargs.get("director_id"),
        director=kwargs.get("director"),
        members=kwargs.get("members", []),
        is_active=kwargs.get("is_active", True),
        profit_percentage=kwargs.get("profit_percentage", Decimal("0.00")),
        created_at=kwargs.get("created_at", datetime.utcnow()),
        updated_at=kwargs.get("updated_at"),
    )


@pytest.mark.asyncio
async def test_list_funeral_homes_orders_newest_first():
    homes = [
        make_funeral_home(name="Newest Home"),
        make_funeral_home(name="Older Home"),
    ]
    db = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                SimpleNamespace(scalar=lambda: len(homes)),
                SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: homes)
                ),
            ]
        )
    )

    result, total = await FuneralHomeService(db).list_funeral_homes(
        offset=6,
        limit=6,
    )

    page_query = db.execute.await_args_list[1].args[0]
    compiled_query = str(page_query)
    assert (
        "ORDER BY funeral_homes.created_at DESC, funeral_homes.id DESC"
        in compiled_query
    )
    assert result == homes
    assert total == len(homes)


@pytest.mark.asyncio
async def test_add_director_rejects_non_director_role():
    funeral_home = make_funeral_home()
    family_admin = make_user(UserRole.FAMILY_ADMIN)
    service = FuneralHomeService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=funeral_home)
    service.db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: family_admin)
    )

    with pytest.raises(PermissionDenied):
        await service.add_director(funeral_home.id, family_admin.id)


@pytest.mark.asyncio
async def test_add_director_rejects_director_already_assigned_elsewhere():
    funeral_home = make_funeral_home()
    director = make_user(UserRole.DIRECTOR, funeral_home_id=uuid4())
    service = FuneralHomeService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=funeral_home)
    service.db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: director)
    )

    with pytest.raises(ConflictError) as exc:
        await service.add_director(funeral_home.id, director.id)

    assert "already assigned" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_add_director_allows_second_director_without_replacing_main():
    existing_director_id = uuid4()
    funeral_home = make_funeral_home(director_id=existing_director_id)
    director = make_user(UserRole.DIRECTOR, funeral_home_id=None)
    service = FuneralHomeService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=funeral_home)
    service.get_by_director = AsyncMock(return_value=None)
    service._cascade_funeral_home = AsyncMock()
    service.db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: director)
    )
    service.db.flush = AsyncMock()

    result = await service.add_director(funeral_home.id, director.id)

    assert funeral_home.director_id == existing_director_id
    assert director.funeral_home_id == funeral_home.id
    assert result == funeral_home


@pytest.mark.asyncio
async def test_remove_director_rejects_main_director():
    director_id = uuid4()
    funeral_home = make_funeral_home(director_id=director_id)
    director = make_user(UserRole.DIRECTOR, id=director_id, funeral_home_id=funeral_home.id)
    service = FuneralHomeService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=funeral_home)
    service.db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: director)
    )

    with pytest.raises(ConflictError) as exc:
        await service.remove_director(funeral_home.id, director.id)

    assert "main director" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_remove_director_main_can_remove_other():
    home_id = uuid4()
    main = make_user(UserRole.DIRECTOR, funeral_home_id=home_id)
    main.funeral_home = make_funeral_home(id=home_id, director_id=main.id)
    funeral_home = make_funeral_home(id=home_id, director_id=main.id)
    other = make_user(UserRole.DIRECTOR, funeral_home_id=home_id)
    service = FuneralHomeService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=funeral_home)
    service._cascade_funeral_home = AsyncMock()
    service.db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: other)
    )
    service.db.flush = AsyncMock()

    result = await service.remove_director(funeral_home.id, other.id, actor=main)

    assert other.funeral_home_id is None
    assert result == funeral_home


@pytest.mark.asyncio
async def test_remove_director_other_director_forbidden():
    home_id = uuid4()
    main_id = uuid4()
    actor = make_user(UserRole.DIRECTOR, funeral_home_id=home_id)
    actor.funeral_home = make_funeral_home(id=home_id, director_id=main_id)
    funeral_home = make_funeral_home(id=home_id, director_id=main_id)
    other = make_user(UserRole.DIRECTOR, funeral_home_id=home_id)
    service = FuneralHomeService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=funeral_home)
    service.db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: other)
    )

    with pytest.raises(PermissionDenied):
        await service.remove_director(funeral_home.id, other.id, actor=actor)


@pytest.mark.asyncio
async def test_create_funeral_home_assigns_director_when_provided(monkeypatch):
    db = SimpleNamespace(commit=AsyncMock())
    director = make_user(UserRole.DIRECTOR)
    created = make_funeral_home(director_id=director.id, director=director)
    service = SimpleNamespace(
        create=AsyncMock(return_value=created),
        get_by_id=AsyncMock(return_value=created),
        list_directors=AsyncMock(return_value=[director]),
        count_families=AsyncMock(return_value=0),
    )
    current_user = make_user(UserRole.SUPER_ADMIN)

    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.create_funeral_home(
        funeral_home_data=FuneralHomeCreate(name="Riverside Chapel", director_id=director.id),
        background_tasks=BackgroundTasks(),
        db=db,
        current_user=current_user,
    )

    service.create.assert_awaited_once()
    assert response.director_id == director.id
    assert response.family_count == 0
    assert len(response.directors) == 1


@pytest.mark.asyncio
async def test_get_my_funeral_home_returns_409_when_unassigned():
    db = SimpleNamespace()
    current_user = make_user(UserRole.DIRECTOR, funeral_home_id=None)

    with pytest.raises(HTTPException) as exc:
        await funeral_homes_api.get_my_funeral_home(db=db, current_user=current_user)

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_add_director_endpoint_maps_conflict(monkeypatch):
    db = SimpleNamespace(commit=AsyncMock())
    current_user = make_user(UserRole.SUPER_ADMIN)
    service = SimpleNamespace(
        add_director=AsyncMock(side_effect=ConflictError("already assigned"))
    )

    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    with pytest.raises(HTTPException) as exc:
        await funeral_homes_api.add_director(
            funeral_home_id=uuid4(),
            request=AssignDirectorRequest(user_id=uuid4()),
            db=db,
            current_user=current_user,
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_set_main_director_endpoint_maps_conflict(monkeypatch):
    db = SimpleNamespace(commit=AsyncMock())
    current_user = make_user(UserRole.SUPER_ADMIN)
    service = SimpleNamespace(
        set_main_director=AsyncMock(side_effect=ConflictError("must already belong"))
    )

    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    with pytest.raises(HTTPException) as exc:
        await funeral_homes_api.set_main_director(
            funeral_home_id=uuid4(),
            request=SetMainDirectorRequest(user_id=uuid4()),
            db=db,
            current_user=current_user,
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_create_funeral_home_persists_commission(monkeypatch):
    db = SimpleNamespace(commit=AsyncMock())
    created = make_funeral_home(profit_percentage=Decimal("12.50"))
    service = SimpleNamespace(
        create=AsyncMock(return_value=created),
        get_by_id=AsyncMock(return_value=created),
        list_directors=AsyncMock(return_value=[]),
        count_families=AsyncMock(return_value=0),
    )
    current_user = make_user(UserRole.SUPER_ADMIN)

    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.create_funeral_home(
        funeral_home_data=FuneralHomeCreate(
            name="Riverside Chapel",
            profit_percentage=Decimal("12.50"),
        ),
        background_tasks=BackgroundTasks(),
        db=db,
        current_user=current_user,
    )

    assert service.create.await_args.kwargs["profit_percentage"] == Decimal("12.50")
    assert response.profit_percentage == Decimal("12.50")


@pytest.mark.asyncio
async def test_get_funeral_home_shows_commission_to_super_admin(monkeypatch):
    home = make_funeral_home(profit_percentage=Decimal("20.00"))
    service = SimpleNamespace(
        get_by_id=AsyncMock(return_value=home),
        list_directors=AsyncMock(return_value=[]),
        count_families=AsyncMock(return_value=0),
    )
    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.get_funeral_home(
        funeral_home_id=home.id,
        db=SimpleNamespace(),
        current_user=make_user(UserRole.SUPER_ADMIN),
    )

    assert response.profit_percentage == Decimal("20.00")


@pytest.mark.asyncio
async def test_get_funeral_home_hides_commission_from_director(monkeypatch):
    home = make_funeral_home(profit_percentage=Decimal("20.00"))
    service = SimpleNamespace(
        get_by_id=AsyncMock(return_value=home),
        list_directors=AsyncMock(return_value=[]),
        count_families=AsyncMock(return_value=0),
    )
    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.get_funeral_home(
        funeral_home_id=home.id,
        db=SimpleNamespace(),
        current_user=make_user(UserRole.DIRECTOR, funeral_home_id=home.id),
    )

    assert response.profit_percentage is None


@pytest.mark.asyncio
async def test_get_my_funeral_home_hides_commission_from_director(monkeypatch):
    home = make_funeral_home(profit_percentage=Decimal("20.00"))
    service = SimpleNamespace(
        get_by_id=AsyncMock(return_value=home),
        list_directors=AsyncMock(return_value=[]),
        count_families=AsyncMock(return_value=0),
    )
    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.get_my_funeral_home(
        db=SimpleNamespace(),
        current_user=make_user(UserRole.DIRECTOR, funeral_home_id=home.id),
    )

    assert response.profit_percentage is None


@pytest.mark.asyncio
async def test_update_funeral_home_director_cannot_set_commission(monkeypatch):
    home = make_funeral_home()
    service = SimpleNamespace(get_by_id=AsyncMock(return_value=home), update=AsyncMock())
    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    with pytest.raises(HTTPException) as exc:
        await funeral_homes_api.update_funeral_home(
            funeral_home_id=home.id,
            funeral_home_data=FuneralHomeUpdate(profit_percentage=Decimal("15.00")),
            db=SimpleNamespace(),
            current_user=make_user(UserRole.DIRECTOR, funeral_home_id=home.id),
        )

    assert exc.value.status_code == 403
    service.update.assert_not_called()


@pytest.mark.asyncio
async def test_update_funeral_home_super_admin_sets_commission(monkeypatch):
    home = make_funeral_home(profit_percentage=Decimal("10.00"))
    updated = make_funeral_home(id=home.id, profit_percentage=Decimal("25.00"))
    db = SimpleNamespace(commit=AsyncMock())
    service = SimpleNamespace(
        get_by_id=AsyncMock(side_effect=[home, updated]),
        update=AsyncMock(return_value=updated),
        list_directors=AsyncMock(return_value=[]),
        count_families=AsyncMock(return_value=0),
    )
    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.update_funeral_home(
        funeral_home_id=home.id,
        funeral_home_data=FuneralHomeUpdate(profit_percentage=Decimal("25.00")),
        db=db,
        current_user=make_user(UserRole.SUPER_ADMIN),
    )

    assert service.update.await_args.kwargs["profit_percentage"] == Decimal("25.00")
    assert service.update.await_args.kwargs["profit_percentage_provided"] is True
    assert response.profit_percentage == Decimal("25.00")


@pytest.mark.asyncio
async def test_update_funeral_home_director_can_set_colors(monkeypatch):
    home = make_funeral_home()
    updated = make_funeral_home(
        id=home.id, primary_color="#112233", secondary_color="#445566"
    )
    db = SimpleNamespace(commit=AsyncMock())
    service = SimpleNamespace(
        get_by_id=AsyncMock(side_effect=[home, updated]),
        update=AsyncMock(return_value=updated),
        list_directors=AsyncMock(return_value=[]),
        count_families=AsyncMock(return_value=0),
    )
    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.update_funeral_home(
        funeral_home_id=home.id,
        funeral_home_data=FuneralHomeUpdate(
            primary_color="#112233", secondary_color="#445566"
        ),
        db=db,
        current_user=make_user(UserRole.DIRECTOR, funeral_home_id=home.id),
    )

    assert service.update.await_args.kwargs["primary_color"] == "#112233"
    assert service.update.await_args.kwargs["secondary_color"] == "#445566"
    assert response.primary_color == "#112233"
    assert response.secondary_color == "#445566"


def test_funeral_home_colors_must_be_hex():
    with pytest.raises(ValueError):
        FuneralHomeUpdate(primary_color="red")
    with pytest.raises(ValueError):
        FuneralHomeCreate(name="Chapel", secondary_color="#12345")


@pytest.mark.asyncio
async def test_service_create_uses_default_colors_when_omitted():
    db = SimpleNamespace(add=lambda _: None, flush=AsyncMock(), refresh=AsyncMock())
    created = {}
    db.add = lambda obj: created.setdefault("home", obj)
    service = FuneralHomeService(db)
    service.get_by_id = AsyncMock(return_value=make_funeral_home())

    await service.create(name="Chapel")

    assert created["home"].primary_color == DEFAULT_PRIMARY_COLOR
    assert created["home"].secondary_color == DEFAULT_SECONDARY_COLOR


def test_funeral_home_create_requires_email_when_password_is_set():
    with pytest.raises(ValueError):
        FuneralHomeCreate(name="Chapel", password="password1")


def test_funeral_home_create_rejects_password_and_director_id():
    with pytest.raises(ValueError):
        FuneralHomeCreate(
            name="Chapel",
            email="admin@example.com",
            password="password1",
            director_id=uuid4(),
        )


def test_funeral_home_create_accepts_reserved_local_email():
    payload = FuneralHomeCreate(
        name="Chapel",
        email="test@mail.local",
        password="password1",
    )
    assert payload.email == "test@mail.local"


@pytest.mark.asyncio
async def test_create_funeral_home_provisions_director_when_password_provided(monkeypatch):
    db = SimpleNamespace(commit=AsyncMock())
    director = make_user(UserRole.DIRECTOR, email="admin@example.com")
    created = make_funeral_home(
        email="admin@example.com",
        director_id=director.id,
        director=director,
    )
    service = SimpleNamespace(
        create=AsyncMock(return_value=created),
        get_by_id=AsyncMock(return_value=created),
        list_directors=AsyncMock(return_value=[director]),
        count_families=AsyncMock(return_value=0),
    )
    current_user = make_user(UserRole.SUPER_ADMIN)

    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    response = await funeral_homes_api.create_funeral_home(
        funeral_home_data=FuneralHomeCreate(
            name="Riverside Chapel",
            email="admin@example.com",
            phone="+1 555 330 1000",
            password="password1",
        ),
        background_tasks=BackgroundTasks(),
        db=db,
        current_user=current_user,
    )

    assert service.create.await_args.kwargs["password"] == "password1"
    assert service.create.await_args.kwargs["email"] == "admin@example.com"
    assert service.create.await_args.kwargs["phone"] == "+1 555 330 1000"
    assert response.director_id == director.id
    assert len(response.directors) == 1


@pytest.mark.asyncio
async def test_create_funeral_home_duplicate_director_email_maps_conflict(monkeypatch):
    db = SimpleNamespace(commit=AsyncMock())
    current_user = make_user(UserRole.SUPER_ADMIN)
    service = SimpleNamespace(
        create=AsyncMock(side_effect=ConflictError("User with this email already exists"))
    )
    monkeypatch.setattr(funeral_homes_api, "FuneralHomeService", lambda _: service)

    with pytest.raises(HTTPException) as exc:
        await funeral_homes_api.create_funeral_home(
            funeral_home_data=FuneralHomeCreate(
                name="Riverside Chapel",
                email="admin@example.com",
                password="password1",
            ),
            background_tasks=BackgroundTasks(),
            db=db,
            current_user=current_user,
        )

    assert exc.value.status_code == 409
    assert "already exists" in str(exc.value.detail).lower()


@pytest.mark.asyncio
async def test_service_create_provisions_and_assigns_director(monkeypatch):
    db = SimpleNamespace(add=lambda _: None, flush=AsyncMock(), refresh=AsyncMock())
    created = {}
    db.add = lambda obj: created.setdefault("home", obj)
    director = make_user(UserRole.DIRECTOR, email="admin@example.com")

    class FakeUserManagementService:
        def __init__(self, _db):
            pass

        async def create(self, **kwargs):
            created["user_kwargs"] = kwargs
            return director

    monkeypatch.setattr(
        "app.services.funeral_home_service.UserManagementService",
        FakeUserManagementService,
    )

    service = FuneralHomeService(db)
    service.get_by_id = AsyncMock(return_value=make_funeral_home(director_id=director.id))
    service.add_director = AsyncMock()

    await service.create(
        name="Chapel",
        email="admin@example.com",
        phone="+1 555 330 1000",
        password="password1",
    )

    assert created["user_kwargs"]["email"] == "admin@example.com"
    assert created["user_kwargs"]["password"] == "password1"
    assert created["user_kwargs"]["role"] == UserRole.DIRECTOR
    service.add_director.assert_awaited_once()
    assert service.add_director.await_args.args[1] == director.id
    assert service.add_director.await_args.kwargs["is_main"] is True


@pytest.mark.asyncio
async def test_service_create_requires_email_when_password_is_set():
    service = FuneralHomeService(AsyncMock())
    with pytest.raises(ValidationError):
        await service.create(name="Chapel", password="password1")
