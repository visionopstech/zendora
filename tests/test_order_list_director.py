from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import orders
from app.core.database import get_db
from app.dependencies.auth import get_current_user
from app.models.gift_collection import GiftCollection
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole


@pytest.mark.parametrize("role", [UserRole.SUPER_ADMIN, UserRole.VENDOR])
def test_list_orders_includes_the_collection_director_when_assigned(monkeypatch, role):
    director = User(
        id=uuid4(), first_name="Dana", last_name="Lee", email="dana@example.com"
    )
    assignments = [director, None]
    page = []
    for tracking_code, assigned_director in enumerate(assignments, start=1):
        collection = GiftCollection(
            id=uuid4(), public_slug=f"collection-{tracking_code}", director=assigned_director
        )
        page.append(
            Order(
                id=uuid4(),
                tracking_code=tracking_code,
                visitor_id=uuid4(),
                gift_collection_id=collection.id,
                gift_collection=collection,
                family_admin_id=uuid4(),
                status=OrderStatus.PAID.value,
                total_amount=Decimal("25.00"),
                currency="USD",
                created_at=datetime.now(timezone.utc),
            )
        )

    service = AsyncMock()
    service.list_orders.return_value = (page, len(page))
    service.get_order_vendor_products.return_value = ([], Decimal("15.00"))
    monkeypatch.setattr(orders, "OrderService", lambda db: service)
    vendor_id = uuid4() if role == UserRole.VENDOR else None
    app = FastAPI()
    app.include_router(orders.router, prefix="/api/orders")
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: User(
        id=uuid4(), role=role.value, vendor_id=vendor_id
    )

    with TestClient(app) as client:
        response = client.get("/api/orders")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assigned, unassigned = body["items"]
    assert assigned["director"] == {
        "id": str(director.id),
        "first_name": "Dana",
        "last_name": "Lee",
        "email": "dana@example.com",
    }
    assert unassigned["director"] is None
    assert service.list_orders.await_args.kwargs["vendor_id"] == vendor_id
    if vendor_id is not None:
        assert assigned["vendor_sales_amount"] == "15.00"
