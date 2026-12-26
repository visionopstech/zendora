import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.api import vendors as vendors_api
from app.models.user import UserRole
from app.schemas.vendor import to_vendor_response, vendor_login_email


def make_user(role: UserRole, **kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        role=role.value,
        email=kwargs.get("email", "user@example.com"),
        first_name=kwargs.get("first_name", "Test"),
        last_name=kwargs.get("last_name", "User"),
    )


def make_vendor(**kwargs):
    return SimpleNamespace(
        id=kwargs.get("id", uuid4()),
        name=kwargs.get("name", "Flowers Co"),
        description=kwargs.get("description"),
        logo_url=kwargs.get("logo_url"),
        standard_processing_time=kwargs.get("standard_processing_time", 3),
        is_active=kwargs.get("is_active", True),
        created_at=kwargs.get("created_at", datetime.utcnow()),
        vendor_users=kwargs.get("vendor_users", []),
    )


def test_vendor_login_email_from_linked_user():
    vendor = make_vendor(vendor_users=[make_user(UserRole.VENDOR, email="blooms@example.com")])
    assert vendor_login_email(vendor) == "blooms@example.com"


def test_vendor_login_email_missing_when_no_user():
    assert vendor_login_email(make_vendor()) is None


def test_vendor_response_includes_login_email():
    vendor = make_vendor(vendor_users=[make_user(UserRole.VENDOR, email="blooms@example.com")])
    payload = to_vendor_response(vendor)
    assert payload.email == "blooms@example.com"
    assert payload.name == "Flowers Co"


def test_vendor_response_email_null_without_login_user():
    payload = to_vendor_response(make_vendor())
    assert payload.email is None


@pytest.mark.asyncio
async def test_list_vendors_includes_email():
    vendors = [
        make_vendor(
            name="Blooms",
            vendor_users=[make_user(UserRole.VENDOR, email="blooms@example.com")],
        ),
        make_vendor(name="No Login"),
    ]
    admin = make_user(UserRole.SUPER_ADMIN)

    with patch.object(vendors_api, "VendorService") as service_cls:
        service_cls.return_value.get_all = AsyncMock(return_value=vendors)
        result = await vendors_api.list_vendors(
            include_inactive=True,
            db=AsyncMock(),
            current_user=admin,
        )

    assert [item.email for item in result] == ["blooms@example.com", None]
    service_cls.return_value.get_all.assert_awaited_once_with(include_inactive=True)
