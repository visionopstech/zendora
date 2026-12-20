import os
from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.models.user import UserRole
from app.schemas.common import _validate_email_address
from app.schemas.user import UserCreate, UserLogin, UserResponse


@pytest.mark.parametrize(
    "email",
    [
        "admin@example.com",
        "director@mockfuneralhome.test",
        "test@mail.local",
        "Admin@Mail.Local",
    ],
)
def test_email_validator_accepts_standard_and_reserved_domains(email):
    normalized = _validate_email_address(email)
    assert "@" in normalized


def test_reserved_local_email_is_normalized():
    assert _validate_email_address("  Test@Mail.Local ") == "Test@mail.local"


@pytest.mark.parametrize(
    "email",
    ["not-an-email", "missing-domain@", "@mail.local", "bad@@mail.local"],
)
def test_email_validator_rejects_invalid_addresses(email):
    with pytest.raises(ValueError):
        _validate_email_address(email)


def test_user_create_accepts_mail_local():
    payload = UserCreate(email="test@mail.local", password="password1", role=UserRole.DIRECTOR)
    assert payload.email == "test@mail.local"


def test_user_login_accepts_mail_local():
    payload = UserLogin(email="test@mail.local", password="password1")
    assert payload.email == "test@mail.local"


def test_user_response_serializes_mail_local():
    user = UserResponse(
        id=uuid4(),
        email="test@mail.local",
        role=UserRole.DIRECTOR,
        is_active=True,
        created_at=datetime.utcnow(),
    )
    assert user.email == "test@mail.local"


def test_user_response_still_rejects_invalid_email():
    with pytest.raises(ValidationError):
        UserResponse(
            id=uuid4(),
            email="not-an-email",
            role=UserRole.DIRECTOR,
            is_active=True,
            created_at=datetime.utcnow(),
        )
