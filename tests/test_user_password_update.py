import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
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

from app.api import users as users_api
from app.core.exceptions import UnauthorizedError
from app.core.security import hash_password, verify_password
from app.models.user import UserRole
from app.schemas.user import PasswordChangeRequest
from app.services.user_management_service import UserManagementService
from app.services.user_service import UserService


def make_user(role: UserRole, **kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        email=kwargs.get("email", "family@example.com"),
        first_name="Fam",
        last_name="Admin",
        role=role.value,
        is_active=True,
        director_id=None,
        funeral_home_id=None,
        vendor_id=None,
        deceased_first_name=None,
        deceased_last_name=None,
        password_hash=kwargs.get("password_hash", hash_password("old-password")),
    )


def make_service(user):
    db = AsyncMock()
    result = AsyncMock()
    result.scalar_one_or_none = lambda: None
    db.execute = AsyncMock(return_value=result)
    service = UserManagementService(db)
    service.get_by_id = AsyncMock(return_value=user)
    return service


@pytest.mark.asyncio
async def test_password_update_hashes_new_password():
    family_admin = make_user(UserRole.FAMILY_ADMIN)
    service = make_service(family_admin)

    await service.update(
        user_id=family_admin.id,
        password="new-password",
    )

    assert verify_password("new-password", family_admin.password_hash)


@pytest.mark.asyncio
async def test_self_password_change_verifies_current_password():
    user = make_user(UserRole.DIRECTOR)
    db = AsyncMock()
    service = UserService(db)
    service.get_by_id = AsyncMock(return_value=user)

    with pytest.raises(UnauthorizedError, match="Current password is incorrect"):
        await service.change_own_password(
            user.id,
            current_password="wrong-password",
            new_password="new-password",
        )

    await service.change_own_password(
        user.id,
        current_password="old-password",
        new_password="new-password",
    )
    assert verify_password("new-password", user.password_hash)


@pytest.mark.asyncio
async def test_passwordless_authenticated_user_can_establish_password():
    user = make_user(UserRole.VISITOR, password_hash=None)
    service = UserService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=user)

    await service.change_own_password(
        user.id,
        current_password=None,
        new_password="new-password",
    )

    assert verify_password("new-password", user.password_hash)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role",
    [
        UserRole.SUPER_ADMIN,
        UserRole.DIRECTOR,
        UserRole.FAMILY_ADMIN,
        UserRole.VISITOR,
        UserRole.VENDOR,
    ],
)
async def test_every_authenticated_role_can_change_own_password(monkeypatch, role):
    user = make_user(role)
    service = SimpleNamespace(change_own_password=AsyncMock(return_value=user))
    monkeypatch.setattr(users_api, "UserService", lambda _db: service)
    db = AsyncMock()

    response = await users_api.change_my_password(
        payload=PasswordChangeRequest(
            current_password="old-password",
            new_password="new-password",
        ),
        db=db,
        current_user=user,
    )

    assert response.message == "Password updated successfully"
    service.change_own_password.assert_awaited_once_with(
        user_id=user.id,
        current_password="old-password",
        new_password="new-password",
    )
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_self_password_endpoint_reports_incorrect_current_password(monkeypatch):
    user = make_user(UserRole.FAMILY_ADMIN)
    service = SimpleNamespace(
        change_own_password=AsyncMock(
            side_effect=UnauthorizedError("Current password is incorrect")
        )
    )
    monkeypatch.setattr(users_api, "UserService", lambda _db: service)

    with pytest.raises(HTTPException) as exc:
        await users_api.change_my_password(
            payload=PasswordChangeRequest(
                current_password="wrong-password",
                new_password="new-password",
            ),
            db=AsyncMock(),
            current_user=user,
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "Current password is incorrect"
