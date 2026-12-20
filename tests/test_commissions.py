import os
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

from app.models.finance import OrderCommission, Wallet, WalletType
from app.models.funeral_home import FuneralHome
from app.models.gift_collection import GiftCollection, PreferredDeliveryLocation
from app.models.order import Order, OrderProduct, OrderStatusHistory
from app.models.user import User
from app.schemas.gift_collection import GiftInCollection
from app.schemas.product import ProductCreate
from app.services.financial_service import FinancialService
from app.services.order_service import OrderService
import app.services.order_service as order_service_module


class FakeSession:
    def __init__(self, collection=None, family=None, funeral_home=None):
        self.collection = collection
        self.family = family
        self.funeral_home = funeral_home
        self.added = []

    async def get(self, model, object_id):
        if model is GiftCollection and self.collection and self.collection.id == object_id:
            return self.collection
        if model is User and self.family and self.family.id == object_id:
            return self.family
        if (
            model is FuneralHome
            and self.funeral_home
            and self.funeral_home.id == object_id
        ):
            return self.funeral_home
        return None

    def add(self, obj):
        if hasattr(obj, "id") and getattr(obj, "id", None) is None:
            obj.id = uuid4()
        self.added.append(obj)

    async def flush(self):
        return None

    async def refresh(self, obj, attribute_names=None):
        return None


def test_product_schema_rejects_price_below_base_price():
    with pytest.raises(PydanticValidationError):
        ProductCreate(
            name="Stroller",
            base_price=Decimal("12.00"),
            price=Decimal("10.00"),
            images=[],
            vendor_ids=[],
        )


def test_product_schema_strips_details_and_rejects_blank_items():
    product = ProductCreate(
        name="Stroller",
        base_price=Decimal("10.00"),
        price=Decimal("12.00"),
        details=["  Foldable  ", "Includes rain cover"],
    )
    assert product.details == ["Foldable", "Includes rain cover"]

    with pytest.raises(PydanticValidationError):
        ProductCreate(
            name="Stroller",
            base_price=Decimal("10.00"),
            price=Decimal("12.00"),
            details=["Foldable", "   "],
        )


def test_gift_in_collection_includes_product_details():
    product = SimpleNamespace(
        id=uuid4(),
        name="Stroller",
        description="A compact stroller",
        details=["Foldable", "Includes rain cover"],
        price=Decimal("12.00"),
        images=[],
        primary_image_url=None,
    )
    gift = GiftInCollection.from_collection_product(
        SimpleNamespace(product=product, quantity=2)
    )
    assert gift.details == ["Foldable", "Includes rain cover"]
    assert gift.quantity == 2


@pytest.mark.asyncio
async def test_order_delivery_address_resolves_to_family_profile():
    family = SimpleNamespace(
        id=uuid4(),
        address={"street": "1 Family Way", "city": "Austin"},
    )
    collection = SimpleNamespace(
        family_admin_id=family.id,
        funeral_home_id=uuid4(),
        preferred_delivery_location=PreferredDeliveryLocation.SELF.value,
        delivery_address={"street": "Legacy address"},
    )
    service = OrderService(FakeSession(family=family))

    resolved = await service._resolve_delivery_address(collection)

    assert resolved == family.address
    assert resolved is not family.address


@pytest.mark.asyncio
async def test_order_delivery_address_resolves_to_funeral_home():
    funeral_home = SimpleNamespace(
        id=uuid4(),
        address={"street": "10 Chapel Road", "city": "Austin"},
    )
    collection = SimpleNamespace(
        family_admin_id=uuid4(),
        funeral_home_id=funeral_home.id,
        preferred_delivery_location=PreferredDeliveryLocation.FUNERAL_HOME.value,
        delivery_address={"street": "Legacy address"},
    )
    service = OrderService(FakeSession(funeral_home=funeral_home))

    resolved = await service._resolve_delivery_address(collection)

    assert resolved == funeral_home.address
    assert resolved is not funeral_home.address


@pytest.mark.asyncio
async def test_financial_service_calculates_director_and_platform_profit_from_retail_price():
    service = FinancialService(FakeSession())
    product = SimpleNamespace(
        id=uuid4(),
        base_price=Decimal("10.00"),
        price=Decimal("20.00"),
    )

    commission = await service.calculate_order_commission(
        products=[product],
        quantities={product.id: 1},
        director_profit_percentage=Decimal("20.00"),
    )

    assert commission["base_amount"] == Decimal("10.00")
    assert commission["final_amount"] == Decimal("20.00")
    assert commission["raw_benefit_amount"] == Decimal("10.00")
    assert commission["director_profit_amount"] == Decimal("4.00")
    assert commission["platform_profit_amount"] == Decimal("6.00")


@pytest.mark.asyncio
async def test_financial_service_clamps_platform_profit_to_zero_when_commission_exceeds_margin():
    service = FinancialService(FakeSession())
    product = SimpleNamespace(
        id=uuid4(),
        base_price=Decimal("18.00"),
        price=Decimal("20.00"),
    )

    commission = await service.calculate_order_commission(
        products=[product],
        quantities={product.id: 1},
        director_profit_percentage=Decimal("20.00"),
    )

    assert commission["director_profit_amount"] == Decimal("4.00")
    assert commission["platform_profit_amount"] == Decimal("0.00")


@pytest.mark.asyncio
async def test_order_service_create_order_creates_commission_snapshot_for_collection_director(monkeypatch):
    delivery_address = {
        "street": "1 Main St",
        "city": "Austin",
        "state": "TX",
        "zip_code": "78701",
        "country": "USA",
        "additional_info": None,
    }
    collection = SimpleNamespace(
        id=uuid4(),
        director_id=uuid4(),
        funeral_home_id=uuid4(),
        delivery_address=delivery_address,
    )
    db = FakeSession(collection=collection)
    financial_service = SimpleNamespace(
        get_funeral_home_profit_percentage=AsyncMock(return_value=Decimal("20.00")),
        calculate_order_commission=AsyncMock(
            return_value={
                "base_amount": Decimal("10.00"),
                "final_amount": Decimal("20.00"),
                "raw_benefit_amount": Decimal("10.00"),
                "director_profit_percentage": Decimal("20.00"),
                "director_profit_amount": Decimal("4.00"),
                "platform_profit_amount": Decimal("6.00"),
            }
        ),
        create_order_commission_snapshot=AsyncMock(),
    )

    monkeypatch.setattr(order_service_module, "FinancialService", lambda _: financial_service)

    service = OrderService(db)
    product = SimpleNamespace(
        id=uuid4(),
        name="Car seat",
        price=Decimal("20.00"),
        base_price=Decimal("10.00"),
    )

    order = await service.create_order(
        visitor_id=uuid4(),
        gift_collection_id=collection.id,
        family_admin_id=uuid4(),
        stripe_session_id="temp_123",
        products=[product],
        quantities={product.id: 1},
    )

    assert order.total_amount == Decimal("20.00")
    assert order.funeral_home_id == collection.funeral_home_id
    assert order.delivery_address == delivery_address
    assert order.delivery_address is not collection.delivery_address
    assert any(isinstance(item, Order) for item in db.added)
    history = next(item for item in db.added if isinstance(item, OrderStatusHistory))
    assert history.order_id == order.id
    assert history.status == "PENDING"
    assert history.changed_by_id is not None
    saved_product = next(item for item in db.added if isinstance(item, OrderProduct))
    assert saved_product.product_price == Decimal("20.00")
    assert saved_product.base_price == Decimal("10.00")
    financial_service.get_funeral_home_profit_percentage.assert_awaited_once_with(
        collection.funeral_home_id
    )
    financial_service.create_order_commission_snapshot.assert_awaited_once_with(
        order_id=order.id,
        director_id=collection.director_id,
        products=[product],
        quantities={product.id: 1},
        funeral_home_id=collection.funeral_home_id,
    )


@pytest.mark.asyncio
async def test_order_service_create_order_without_home_uses_zero_director_profit(monkeypatch):
    collection = SimpleNamespace(
        id=uuid4(), director_id=None, funeral_home_id=None, delivery_address=None
    )
    db = FakeSession(collection=collection)
    financial_service = SimpleNamespace(
        get_funeral_home_profit_percentage=AsyncMock(return_value=Decimal("0.00")),
        calculate_order_commission=AsyncMock(
            return_value={
                "base_amount": Decimal("10.00"),
                "final_amount": Decimal("20.00"),
                "raw_benefit_amount": Decimal("10.00"),
                "director_profit_percentage": Decimal("0.00"),
                "director_profit_amount": Decimal("0.00"),
                "platform_profit_amount": Decimal("10.00"),
            }
        ),
        create_order_commission_snapshot=AsyncMock(),
    )

    monkeypatch.setattr(order_service_module, "FinancialService", lambda _: financial_service)

    service = OrderService(db)
    product = SimpleNamespace(
        id=uuid4(),
        name="Car seat",
        price=Decimal("20.00"),
        base_price=Decimal("10.00"),
    )

    order = await service.create_order(
        visitor_id=uuid4(),
        gift_collection_id=collection.id,
        family_admin_id=uuid4(),
        stripe_session_id="temp_123",
        products=[product],
        quantities={product.id: 1},
    )

    financial_service.get_funeral_home_profit_percentage.assert_awaited_once_with(None)
    financial_service.create_order_commission_snapshot.assert_awaited_once_with(
        order_id=order.id,
        director_id=None,
        products=[product],
        quantities={product.id: 1},
        funeral_home_id=None,
    )
    assert order.funeral_home_id is None


@pytest.mark.asyncio
async def test_order_service_create_order_uses_funeral_home_rate_without_director(monkeypatch):
    collection = SimpleNamespace(
        id=uuid4(), director_id=None, funeral_home_id=uuid4(), delivery_address=None
    )
    db = FakeSession(collection=collection)
    financial_service = SimpleNamespace(
        get_funeral_home_profit_percentage=AsyncMock(return_value=Decimal("20.00")),
        calculate_order_commission=AsyncMock(
            return_value={
                "base_amount": Decimal("10.00"),
                "final_amount": Decimal("20.00"),
                "raw_benefit_amount": Decimal("10.00"),
                "director_profit_percentage": Decimal("20.00"),
                "director_profit_amount": Decimal("4.00"),
                "platform_profit_amount": Decimal("6.00"),
            }
        ),
        create_order_commission_snapshot=AsyncMock(),
    )

    monkeypatch.setattr(order_service_module, "FinancialService", lambda _: financial_service)

    service = OrderService(db)
    product = SimpleNamespace(
        id=uuid4(),
        name="Car seat",
        price=Decimal("20.00"),
        base_price=Decimal("10.00"),
    )

    order = await service.create_order(
        visitor_id=uuid4(),
        gift_collection_id=collection.id,
        family_admin_id=uuid4(),
        stripe_session_id="temp_123",
        products=[product],
        quantities={product.id: 1},
    )

    financial_service.get_funeral_home_profit_percentage.assert_awaited_once_with(
        collection.funeral_home_id
    )
    financial_service.create_order_commission_snapshot.assert_awaited_once_with(
        order_id=order.id,
        director_id=None,
        products=[product],
        quantities={product.id: 1},
        funeral_home_id=collection.funeral_home_id,
    )


@pytest.mark.asyncio
async def test_create_order_commission_snapshot_uses_funeral_home_rate(monkeypatch):
    db = FakeSession()
    service = FinancialService(db)
    monkeypatch.setattr(
        service,
        "get_funeral_home_profit_percentage",
        AsyncMock(return_value=Decimal("20.00")),
    )
    product = SimpleNamespace(
        id=uuid4(),
        base_price=Decimal("10.00"),
        price=Decimal("20.00"),
    )
    director_id = uuid4()
    funeral_home_id = uuid4()

    commission = await service.create_order_commission_snapshot(
        order_id=uuid4(),
        director_id=director_id,
        products=[product],
        quantities={product.id: 1},
        funeral_home_id=funeral_home_id,
    )

    assert isinstance(commission, OrderCommission)
    assert commission.director_id == director_id
    assert commission.director_profit_percentage == Decimal("20.00")
    assert commission.director_profit_amount == Decimal("4.00")
    service.get_funeral_home_profit_percentage.assert_awaited_once_with(funeral_home_id)


@pytest.mark.asyncio
async def test_get_funeral_home_profit_percentage_missing_home_is_zero():
    service = FinancialService(FakeSession())
    assert await service.get_funeral_home_profit_percentage(None) == Decimal("0.00")


@pytest.mark.asyncio
async def test_get_funeral_home_profit_percentage_returns_home_rate():
    funeral_home_id = uuid4()
    db = AsyncMock()
    db.execute = AsyncMock(
        return_value=SimpleNamespace(scalar_one_or_none=lambda: Decimal("15.50"))
    )
    service = FinancialService(db)

    assert await service.get_funeral_home_profit_percentage(funeral_home_id) == Decimal("15.50")
    db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_financial_service_credit_order_commission_is_idempotent(monkeypatch):
    db = FakeSession()
    service = FinancialService(db)
    commission = SimpleNamespace(
        director_id=uuid4(),
        director_profit_amount=Decimal("4.00"),
        platform_profit_amount=Decimal("6.00"),
        credited_at=None,
    )
    director_wallet = Wallet(
        id=uuid4(),
        wallet_type=WalletType.DIRECTOR.value,
        director_id=commission.director_id,
        balance=Decimal("0.00"),
        currency="USD",
    )
    platform_wallet = Wallet(
        id=uuid4(),
        wallet_type=WalletType.PLATFORM.value,
        balance=Decimal("0.00"),
        currency="USD",
    )

    monkeypatch.setattr(service, "get_order_commission", AsyncMock(return_value=commission))
    monkeypatch.setattr(service, "get_or_create_director_wallet", AsyncMock(return_value=director_wallet))
    monkeypatch.setattr(service, "get_or_create_platform_wallet", AsyncMock(return_value=platform_wallet))

    first_credit = await service.credit_order_commission(uuid4())
    added_transactions_after_first_credit = len(db.added)
    second_credit = await service.credit_order_commission(uuid4())

    assert first_credit is True
    assert second_credit is False
    assert director_wallet.balance == Decimal("4.00")
    assert platform_wallet.balance == Decimal("6.00")
    assert commission.credited_at is not None
    assert len(db.added) == added_transactions_after_first_credit
