import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.models.foveo_outbound_event import (  # noqa: E402
    FoveoOutboundEvent,
    FoveoOutboundEventStatus,
    FoveoOutboundEventType,
)
from app.models.gift_collection import GiftCollectionStatus  # noqa: E402
from app.services.foveo_outbound_service import (  # noqa: E402
    FoveoOutboundService,
    RetryableFoveoOutboundError,
    deliver_pending_foveo_outbound_events,
    foveo_collection_events_url,
)
from app.services.gift_collection_service import GiftCollectionService  # noqa: E402


FOVEO_SECRET = "test-foveo-secret"


def _configure(monkeypatch, *, base_url="https://foveo.example"):
    monkeypatch.setattr(
        "app.services.foveo_outbound_service.settings.foveo_api_base_url",
        base_url,
    )
    monkeypatch.setattr(
        "app.services.foveo_outbound_service.settings.foveo_sync_secret",
        FOVEO_SECRET,
    )
    monkeypatch.setattr(
        "app.services.foveo_outbound_service.settings.foveo_collection_events_path",
        "/v1/str/zendora/collections/events/",
    )
    monkeypatch.setattr(
        "app.services.foveo_outbound_service.settings.foveo_http_timeout_seconds",
        10.0,
    )


def _collection(**kwargs):
    data = dict(
        id=uuid4(),
        foveo_stream_id=123,
        public_slug="k3x9qm2v7a",
        status=GiftCollectionStatus.PUBLISHED.value,
        family_admin_id=uuid4(),
    )
    data.update(kwargs)
    return SimpleNamespace(**data)


class FakeAsyncSession:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        return None

    async def execute(self, _query):
        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        return result


@pytest.mark.asyncio
async def test_record_deleted_skips_unlinked_collection(monkeypatch):
    _configure(monkeypatch)
    db = FakeAsyncSession()
    event = await FoveoOutboundService(db).record_collection_deleted(
        _collection(foveo_stream_id=None)
    )
    assert event is None
    assert db.added == []


@pytest.mark.asyncio
async def test_record_deleted_skips_when_outbound_is_not_configured(monkeypatch):
    _configure(monkeypatch, base_url=None)
    db = FakeAsyncSession()
    event = await FoveoOutboundService(db).record_collection_deleted(_collection())
    assert event is None
    assert db.added == []


@pytest.mark.asyncio
async def test_record_inactive_payload_uses_stream_id(monkeypatch):
    _configure(monkeypatch)
    db = FakeAsyncSession()
    collection = _collection()
    event = await FoveoOutboundService(db).record_collection_inactive(collection)

    assert event is not None
    assert event.event == FoveoOutboundEventType.COLLECTION_INACTIVE.value
    assert event.foveo_stream_id == 123
    assert event.status == FoveoOutboundEventStatus.PENDING.value
    assert event.payload["event"] == "collection.inactive"
    assert event.payload["foveo_stream_id"] == 123
    assert event.payload["zendora_collection_id"] == str(collection.id)
    assert event.payload["public_slug"] == "k3x9qm2v7a"
    assert event.payload["status"] == "DRAFT"


@pytest.mark.asyncio
async def test_deactivate_records_inactive_for_linked_collection(monkeypatch):
    _configure(monkeypatch)
    collection = _collection()
    service = GiftCollectionService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=collection)
    service.db.flush = AsyncMock()
    service.db.refresh = AsyncMock()
    recorded = {}

    async def fake_record(self, linked):
        recorded["collection"] = linked
        return SimpleNamespace(event_id=uuid4())

    monkeypatch.setattr(
        "app.services.gift_collection_service.FoveoOutboundService.record_collection_inactive",
        fake_record,
    )

    result = await service.deactivate(collection.id)
    assert result.status == GiftCollectionStatus.DRAFT.value
    assert recorded["collection"] is collection


@pytest.mark.asyncio
async def test_delete_records_deleted_before_removing_row(monkeypatch):
    _configure(monkeypatch)
    collection = _collection()
    service = GiftCollectionService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=collection)
    service.db.delete = AsyncMock()
    service.db.flush = AsyncMock()
    recorded = {}

    async def fake_record(self, linked):
        recorded["collection"] = linked
        return SimpleNamespace(event_id=uuid4())

    monkeypatch.setattr(
        "app.services.gift_collection_service.FoveoOutboundService.record_collection_deleted",
        fake_record,
    )

    await service.delete(collection.id)
    assert recorded["collection"] is collection
    service.db.delete.assert_awaited_once_with(collection)


@pytest.mark.asyncio
async def test_publish_records_active_for_linked_collection(monkeypatch):
    _configure(monkeypatch)
    collection = _collection(status=GiftCollectionStatus.DRAFT.value, director_id=None)
    service = GiftCollectionService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=collection)
    service.get_published_by_family_admin = AsyncMock(return_value=None)
    service.db.flush = AsyncMock()
    service.db.refresh = AsyncMock()
    recorded = {}

    async def fake_record(self, linked):
        recorded["collection"] = linked
        return SimpleNamespace(event_id=uuid4())

    monkeypatch.setattr(
        "app.services.gift_collection_service.FoveoOutboundService.record_collection_active",
        fake_record,
    )

    result = await service.publish(collection.id, collection.family_admin_id)
    assert result.status == GiftCollectionStatus.PUBLISHED.value
    assert recorded["collection"] is collection


@pytest.mark.asyncio
async def test_activate_for_foveo_republishes_same_collection_id(monkeypatch):
    _configure(monkeypatch)
    collection = _collection(status=GiftCollectionStatus.DRAFT.value)
    service = GiftCollectionService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=collection)
    recorded = {}

    async def fake_publish(gift_collection_id, family_admin_id, *, enforce_director_limits=True):
        collection.status = GiftCollectionStatus.PUBLISHED.value
        recorded["published"] = gift_collection_id
        return collection

    service.publish = fake_publish

    published, changed = await service.activate_for_foveo(
        collection.id, foveo_stream_id=123
    )
    assert changed is True
    assert published.id == collection.id
    assert published.status == GiftCollectionStatus.PUBLISHED.value
    assert recorded["published"] == collection.id

    again, changed_again = await service.activate_for_foveo(
        collection.id, foveo_stream_id=123
    )
    assert changed_again is False
    assert again.id == collection.id


@pytest.mark.asyncio
async def test_activate_for_foveo_missing_collection_asks_for_resync():
    from app.core.exceptions import NotFoundException

    service = GiftCollectionService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=None)
    with pytest.raises(NotFoundException, match="Sync the stream again"):
        await service.activate_for_foveo(uuid4(), foveo_stream_id=123)


def test_collection_events_url_joins_base_and_path(monkeypatch):
    _configure(monkeypatch)
    assert (
        foveo_collection_events_url()
        == "https://foveo.example/v1/str/zendora/collections/events/"
    )


def _pending_event():
    event_id = uuid4()
    collection_id = uuid4()
    return FoveoOutboundEvent(
        event_id=event_id,
        event=FoveoOutboundEventType.COLLECTION_DELETED.value,
        foveo_stream_id=123,
        payload={
            "event_id": str(event_id),
            "event": "collection.deleted",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "foveo_stream_id": 123,
            "zendora_collection_id": str(collection_id),
            "public_slug": "k3x9qm2v7a",
            "status": None,
        },
        status=FoveoOutboundEventStatus.PENDING.value,
        attempts=0,
        created_at=datetime.now(timezone.utc),
    )


class FakeSyncSession:
    def __init__(self, events):
        self.events = events
        self.committed = False

    def execute(self, _query):
        result = MagicMock()
        result.scalars.return_value = self.events
        return result

    def flush(self):
        return None

    def commit(self):
        self.committed = True


def test_deliver_marks_event_delivered_on_200(monkeypatch):
    _configure(monkeypatch)
    event = _pending_event()
    db = FakeSyncSession([event])

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://foveo.example/v1/str/zendora/collections/events/"
        assert request.headers["Authorization"] == f"Bearer {FOVEO_SECRET}"
        return httpx.Response(200, json={"status": "applied"})

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    monkeypatch.setattr(
        "app.services.foveo_outbound_service.httpx.Client",
        lambda timeout=None: real_client(transport=transport, timeout=timeout),
    )

    result = deliver_pending_foveo_outbound_events(db)
    assert result["delivered"] == 1
    assert event.status == FoveoOutboundEventStatus.DELIVERED.value
    assert event.attempts == 1
    assert db.committed is True


def test_deliver_retries_on_503(monkeypatch):
    _configure(monkeypatch)
    event = _pending_event()
    db = FakeSyncSession([event])
    transport = httpx.MockTransport(lambda _request: httpx.Response(503))
    real_client = httpx.Client
    monkeypatch.setattr(
        "app.services.foveo_outbound_service.httpx.Client",
        lambda timeout=None: real_client(transport=transport, timeout=timeout),
    )

    with pytest.raises(RetryableFoveoOutboundError):
        deliver_pending_foveo_outbound_events(db)
    assert event.status == FoveoOutboundEventStatus.PENDING.value
    assert event.last_error == "HTTP 503"
    assert db.committed is True


def test_deliver_marks_failed_on_401(monkeypatch):
    _configure(monkeypatch)
    event = _pending_event()
    db = FakeSyncSession([event])
    transport = httpx.MockTransport(lambda _request: httpx.Response(401))
    real_client = httpx.Client
    monkeypatch.setattr(
        "app.services.foveo_outbound_service.httpx.Client",
        lambda timeout=None: real_client(transport=transport, timeout=timeout),
    )

    result = deliver_pending_foveo_outbound_events(db)
    assert result["failed"] == 1
    assert event.status == FoveoOutboundEventStatus.FAILED.value
    assert event.last_error == "HTTP 401"
