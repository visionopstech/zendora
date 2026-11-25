from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import orders
from app.core.database import get_db
from app.dependencies.auth import get_current_user
from app.models.user import UserRole


@pytest.mark.parametrize(
    ("date_from", "expected"),
    [
        ("2026-10-26", datetime(2026, 10, 26)),
        ("2026-10-26T14:30:00", datetime(2026, 10, 26, 14, 30)),
    ],
)
def test_list_orders_accepts_date_or_datetime_for_date_from(date_from, expected):
    app = FastAPI()
    app.include_router(orders.router, prefix="/orders")

    async def override_db():
        yield AsyncMock()

    async def override_current_user():
        return SimpleNamespace(
            id=uuid4(),
            role=UserRole.SUPER_ADMIN.value,
            vendor_id=None,
        )

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_current_user

    order_service = AsyncMock()
    order_service.list_orders.return_value = ([], 0)

    with patch("app.api.orders.OrderService", return_value=order_service):
        response = TestClient(app).get("/orders?date_from=" + date_from)

    assert response.status_code == 200
    assert order_service.list_orders.await_args.kwargs["date_from"] == expected
