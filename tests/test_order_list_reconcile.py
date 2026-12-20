import os
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_mock")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "pk_test_mock")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_test_mock")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import orders
from app.core.database import get_db
from app.dependencies.auth import get_current_user
from app.models.order import Order, OrderStatus
from app.models.user import UserRole


def _pending_order():
    return Order(
        id=uuid4(),
        tracking_code=42,
        visitor_id=uuid4(),
        gift_collection_id=uuid4(),
        family_admin_id=uuid4(),
        status=OrderStatus.PENDING.value,
        total_amount=Decimal("25.00"),
        currency="USD",
        created_at=datetime.now(timezone.utc),
        stripe_session_id="cs_test_paid",
    )


def _list_app(monkeypatch, page, *, db=None):
    service = AsyncMock()
    service.list_orders.return_value = (page, len(page))
    monkeypatch.setattr(orders, "OrderService", lambda _db: service)

    app = FastAPI()
    app.include_router(orders.router, prefix="/api/orders")

    session = db if db is not None else AsyncMock()

    async def override_db():
        yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=uuid4(),
        role=UserRole.VISITOR.value,
        vendor_id=None,
    )
    return app, service, session


def test_list_orders_reconciles_paid_checkout_without_opening_detail(monkeypatch):
    order = _pending_order()

    async def mark_paid(candidate):
        candidate.status = OrderStatus.PAID.value
        return True

    monkeypatch.setattr(orders, "reconcile_order_status", mark_paid)
    app, _service, db = _list_app(monkeypatch, [order])

    with TestClient(app) as client:
        response = client.get("/api/orders")

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["status"] == OrderStatus.PAID.value
    db.refresh.assert_awaited()


def test_list_orders_requeries_action_required_filter_after_reconcile(monkeypatch):
    pending = _pending_order()

    async def mark_paid(candidate):
        if candidate.status == OrderStatus.PENDING.value:
            candidate.status = OrderStatus.PAID.value
            return True
        return False

    monkeypatch.setattr(orders, "reconcile_order_status", mark_paid)
    app, service, _db = _list_app(monkeypatch, [pending])
    service.list_orders.side_effect = [([pending], 1), ([], 0)]

    with TestClient(app) as client:
        response = client.get("/api/orders", params={"status": "PENDING"})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 0
    assert body["items"] == []
    assert service.list_orders.await_count == 2
    assert service.list_orders.await_args.kwargs["status"] == OrderStatus.PENDING


@pytest.mark.parametrize("status", [OrderStatus.PAID.value, OrderStatus.PENDING.value])
def test_list_orders_skips_refresh_when_reconcile_does_not_change_status(monkeypatch, status):
    order = _pending_order()
    order.status = status

    monkeypatch.setattr(orders, "reconcile_order_status", AsyncMock(return_value=False))
    app, service, db = _list_app(monkeypatch, [order])

    with TestClient(app) as client:
        response = client.get("/api/orders")

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == status
    db.refresh.assert_not_awaited()
    assert service.list_orders.await_count == 1
