from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.foveo_outbound_event import FoveoOutboundEventType


class FoveoCollectionLifecycleEvent(BaseModel):
    """Payload Zendora POSTs to Foveo when a linked gift collection changes."""

    event_id: UUID
    event: FoveoOutboundEventType
    occurred_at: datetime
    foveo_stream_id: int
    zendora_collection_id: UUID
    public_slug: Optional[str] = None
    status: Optional[str] = Field(
        None,
        description="Zendora collection status after the change. Null when deleted.",
    )
