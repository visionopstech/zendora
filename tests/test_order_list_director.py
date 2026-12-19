from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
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


def _order_page(director):
    assignments = [director, None]
    page = []
    for tracking_code, assigned_director in enumerate(assignments, start=1):
        collection = GiftCollection(
            id=uuid4(),
            public_slug=f"collection-{tracking_code}",
            director=assigned_director,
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
    return page


def _director_user(*, main: bool):
    funeral_home_id = uuid4()
    director_id = uuid4()
    return SimpleNamespace(
        id=director_id,
        role=UserRole.DIRECTOR.value,
        vendor_id=None,
        funeral_home_id=funeral_home_id,
        funeral_home=SimpleNamespace(
            id=funeral_home_id,
            director_id=director_id if main else uuid4(),
        ),
        directed_funeral_home=(
            SimpleNamespace(id=funeral_home_id) if main else None
        ),
    )


def test_list_orders_includes_director_for_main_director(monkeypatch):
    director = User(
        id=uuid4(), first_name="Dana", last_name="Lee", email="dana@example.com"
    )
    page = _order_page(director)
    service = AsyncMock()
    service.list_orders.return_value = (page, len(page))
    monkeypatch.setattr(orders, "OrderService", lambda db: service)

    current_user = _director_user(main=True)
    app = FastAPI()
    app.include_router(orders.router, prefix="/api/orders")
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: current_user

    with TestClient(app) as client:
        response = client.get("/api/orders")

    assert response.status_code == 200
    assigned, unassigned = response.json()["items"]
    assert assigned["director"] == {
        "id": str(director.id),
        "first_name": "Dana",
        "last_name": "Lee",
        "email": "dana@example.com",
    }
    assert unassigned["director"] is None
    assert service.list_orders.await_args.kwargs["funeral_home_id"] == current_user.funeral_home_id
    assert service.list_orders.await_args.kwargs["director_id"] is None


def test_list_orders_hides_director_from_regular_director(monkeypatch):
    director = User(
        id=uuid4(), first_name="Dana", last_name="Lee", email="dana@example.com"
    )
    page = _order_page(director)
    service = AsyncMock()
    service.list_orders.return_value = (page, len(page))
    monkeypatch.setattr(orders, "OrderService", lambda db: service)

    current_user = _director_user(main=False)
    app = FastAPI()
    app.include_router(orders.router, prefix="/api/orders")
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: current_user

    with TestClient(app) as client:
        response = client.get("/api/orders")

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["director"] for item in items] == [None, None]
    assert service.list_orders.await_args.kwargs["director_id"] == current_user.id
    assert service.list_orders.await_args.kwargs["funeral_home_id"] is None
