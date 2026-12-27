import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.foveo_outbound_event import (
    FoveoOutboundEvent,
    FoveoOutboundEventStatus,
    FoveoOutboundEventType,
)
from app.models.gift_collection import GiftCollection, GiftCollectionStatus
from app.schemas.foveo_outbound import FoveoCollectionLifecycleEvent

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class RetryableFoveoOutboundError(Exception):
    """Foveo was unreachable or returned a retryable HTTP status."""


def foveo_outbound_configured() -> bool:
    """Outbound collection events need both a Foveo base URL and the shared secret."""
    return bool(settings.foveo_api_base_url and settings.foveo_sync_secret)


def foveo_collection_events_url() -> str:
    """Absolute URL of the Foveo endpoint that receives collection lifecycle events."""
    base = (settings.foveo_api_base_url or "").rstrip("/")
    path = settings.foveo_collection_events_path
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{base}{path}"


class FoveoOutboundService:
    """Record and deliver Zendora → Foveo collection lifecycle events."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def record_collection_inactive(
        self, collection: GiftCollection
    ) -> Optional[FoveoOutboundEvent]:
        return await self._record(
            collection,
            FoveoOutboundEventType.COLLECTION_INACTIVE,
            status=GiftCollectionStatus.DRAFT.value,
        )

    async def record_collection_active(
        self, collection: GiftCollection
    ) -> Optional[FoveoOutboundEvent]:
        return await self._record(
            collection,
            FoveoOutboundEventType.COLLECTION_ACTIVE,
            status=GiftCollectionStatus.PUBLISHED.value,
        )

    async def record_collection_deleted(
        self, collection: GiftCollection
    ) -> Optional[FoveoOutboundEvent]:
        return await self._record(
            collection,
            FoveoOutboundEventType.COLLECTION_DELETED,
            status=None,
        )

    async def record_deleted_for_family(
        self, family_admin_id: UUID
    ) -> list[FoveoOutboundEvent]:
        """Queue deleted events for every Foveo-linked collection a family owns."""
        result = await self.db.execute(
            select(GiftCollection).where(
                GiftCollection.family_admin_id == family_admin_id,
                GiftCollection.foveo_stream_id.is_not(None),
            )
        )
        events: list[FoveoOutboundEvent] = []
        for collection in result.scalars().all():
            event = await self.record_collection_deleted(collection)
            if event is not None:
                events.append(event)
        return events

    async def _record(
        self,
        collection: GiftCollection,
        event_type: FoveoOutboundEventType,
        *,
        status: Optional[str],
    ) -> Optional[FoveoOutboundEvent]:
        if getattr(collection, "foveo_stream_id", None) is None:
            return None
        if not foveo_outbound_configured():
            logger.info(
                "Skipping Foveo %s for collection %s: outbound Foveo API is not configured",
                event_type.value,
                collection.id,
            )
            return None

        occurred_at = datetime.now(timezone.utc)
        event_id = uuid4()
        payload = FoveoCollectionLifecycleEvent(
            event_id=event_id,
            event=event_type,
            occurred_at=occurred_at,
            foveo_stream_id=collection.foveo_stream_id,
            zendora_collection_id=collection.id,
            public_slug=collection.public_slug,
            status=status,
        )
        row = FoveoOutboundEvent(
            event_id=event_id,
            event=event_type.value,
            foveo_stream_id=collection.foveo_stream_id,
            payload=payload.model_dump(mode="json"),
            status=FoveoOutboundEventStatus.PENDING.value,
            attempts=0,
            created_at=occurred_at,
        )
        self.db.add(row)
        await self.db.flush()
        return row


def deliver_pending_foveo_outbound_events(db: Session) -> dict:
    """POST every pending outbound event. Used by the Celery worker."""
    if not foveo_outbound_configured():
        return {"status": "disabled", "delivered": 0, "failed": 0}

    pending = list(
        db.execute(
            select(FoveoOutboundEvent)
            .where(FoveoOutboundEvent.status == FoveoOutboundEventStatus.PENDING.value)
            .order_by(FoveoOutboundEvent.created_at.asc())
        ).scalars()
    )
    delivered = 0
    failed = 0
    retryable = False
    for event in pending:
        try:
            outcome = _deliver_one(db, event)
            if outcome == "delivered":
                delivered += 1
            else:
                failed += 1
        except RetryableFoveoOutboundError:
            retryable = True
            failed += 1
        except Exception:
            failed += 1
            logger.exception(
                "Permanent failure delivering Foveo outbound event %s",
                event.event_id,
            )
    db.commit()
    if retryable:
        raise RetryableFoveoOutboundError("One or more Foveo outbound events need retry")
    return {"status": "ok", "delivered": delivered, "failed": failed}


def _deliver_one(db: Session, event: FoveoOutboundEvent) -> str:
    event.attempts += 1
    headers = {
        "Authorization": f"Bearer {settings.foveo_sync_secret}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        with httpx.Client(timeout=settings.foveo_http_timeout_seconds) as client:
            response = client.post(
                foveo_collection_events_url(),
                json=event.payload,
                headers=headers,
            )
    except httpx.TransportError as exc:
        event.last_error = f"transport error: {exc}"
        db.flush()
        raise RetryableFoveoOutboundError(str(exc)) from exc

    if response.status_code in _RETRYABLE_STATUS_CODES:
        event.last_error = f"HTTP {response.status_code}"
        db.flush()
        raise RetryableFoveoOutboundError(event.last_error)

    if response.status_code >= 400:
        event.status = FoveoOutboundEventStatus.FAILED.value
        event.last_error = f"HTTP {response.status_code}"
        db.flush()
        logger.warning(
            "Foveo rejected outbound event %s with HTTP %s",
            event.event_id,
            response.status_code,
        )
        return "failed"

    event.status = FoveoOutboundEventStatus.DELIVERED.value
    event.last_error = None
    event.delivered_at = datetime.now(timezone.utc)
    db.flush()
    return "delivered"


def enqueue_foveo_outbound_delivery() -> None:
    """Queue delivery after the Zendora transaction commits. Never raises."""
    if not foveo_outbound_configured():
        return
    try:
        from app.tasks.foveo_outbound_tasks import deliver_foveo_outbound_events

        deliver_foveo_outbound_events.delay()
    except Exception:
        logger.exception("Failed to enqueue Foveo outbound collection event delivery")
