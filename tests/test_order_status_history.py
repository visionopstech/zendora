import os
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError as PydanticValidationError

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.api import orders as orders_api
from app.models.order import OrderStatus, OrderStatusHistory
from app.models.user import UserRole
from app.schemas.order import OrderStatusUpdate, OrderUpdate
from app.services.order_service import OrderService


class FakeSession:
    def __init__(self):
        self.added = []

    def add(self, item):
        if getattr(item, "id", None) is None:
            item.id = uuid4()
        self.added.append(item)

    async def flush(self):
        return None

    async def refresh(self, _item, _attribute_names=None):
        return None


def make_order(**kwargs):
    order_id = kwargs.get("id", uuid4())
    return SimpleNamespace(
        id=order_id,
        visitor_id=kwargs.get("visitor_id", uuid4()),
        gift_collection_id=kwargs.get("gift_collection_id", uuid4()),
        family_admin_id=kwargs.get("family_admin_id", uuid4()),
        funeral_home_id=kwargs.get("funeral_home_id", uuid4()),
        status=kwargs.get("status", OrderStatus.PAID.value),
        total_amount=kwargs.get("total_amount", Decimal("20.00")),
        currency="USD",
        created_at=kwargs.get("created_at", datetime.now(timezone.utc)),
        paid_at=kwargs.get("paid_at"),
        delivery_address=None,
        products=[],
        status_history=kwargs.get("status_history", []),
        visitor=None,
        family_admin=None,
        funeral_home=None,
        gift_collection=None,
    )


@pytest.mark.asyncio
async def test_change_status_appends_exact_transition_time():
    changed_at = datetime(2026, 11, 29, 9, 15, tzinfo=timezone.utc)
    order = make_order(status=OrderStatus.PAID.value)
    db = FakeSession()
    service = OrderService(db)
    service.get_by_id = AsyncMock(return_value=order)

    updated = await service.change_status(
        order.id,
        OrderStatus.PROCESSING,
        changed_at=changed_at,
    )

    assert updated.status == OrderStatus.PROCESSING.value
    history = next(item for item in db.added if isinstance(item, OrderStatusHistory))
    assert history.order_id == order.id
    assert history.status == OrderStatus.PROCESSING.value
    assert history.changed_at == changed_at


@pytest.mark.asyncio
async def test_change_status_to_paid_sets_matching_paid_timestamp():
    changed_at = datetime(2026, 11, 29, 9, 20, tzinfo=timezone.utc)
    order = make_order(status=OrderStatus.PENDING.value, paid_at=None)
    db = FakeSession()
    service = OrderService(db)
    service.get_by_id = AsyncMock(return_value=order)

    await service.change_status(
        order.id,
        OrderStatus.PAID,
        changed_at=changed_at,
    )

    assert order.paid_at == changed_at
    history = next(item for item in db.added if isinstance(item, OrderStatusHistory))
    assert history.changed_at == order.paid_at


@pytest.mark.asyncio
async def test_setting_same_status_does_not_duplicate_history():
    order = make_order(status=OrderStatus.PROCESSING.value)
    db = FakeSession()
    service = OrderService(db)
    service.get_by_id = AsyncMock(return_value=order)

    await service.change_status(order.id, OrderStatus.PROCESSING)

    assert db.added == []


def test_general_order_update_rejects_status_field():
    with pytest.raises(PydanticValidationError):
        OrderUpdate(status=OrderStatus.COMPLETED)


@pytest.mark.asyncio
async def test_status_endpoint_uses_transition_service_and_returns_history(monkeypatch):
    changed_at = datetime(2026, 11, 29, 9, 30, tzinfo=timezone.utc)
    history = SimpleNamespace(
        id=uuid4(),
        status=OrderStatus.PROCESSING.value,
        changed_at=changed_at,
    )
    order = make_order(
        status=OrderStatus.PROCESSING.value,
        status_history=[history],
    )
    service = SimpleNamespace(
        change_status=AsyncMock(return_value=order),
        get_by_id=AsyncMock(return_value=order),
    )
    monkeypatch.setattr(orders_api, "OrderService", lambda _db: service)
    db = SimpleNamespace(commit=AsyncMock())
    current_user = SimpleNamespace(
        role=UserRole.SUPER_ADMIN.value,
        vendor_id=None,
    )

    response = await orders_api.change_order_status(
        order_id=order.id,
        order_data=OrderStatusUpdate(status=OrderStatus.PROCESSING),
        db=db,
        current_user=current_user,
    )

    service.change_status.assert_awaited_once_with(
        order.id,
        OrderStatus.PROCESSING,
    )
    db.commit.assert_awaited_once()
    assert response.status == OrderStatus.PROCESSING
    assert response.status_history[0].changed_at == changed_at
