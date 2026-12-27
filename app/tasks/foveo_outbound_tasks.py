import logging

from sqlalchemy.orm import Session

from app.core.celery_app import celery_app
from app.core.database import sync_engine
from app.services.foveo_outbound_service import (
    RetryableFoveoOutboundError,
    deliver_pending_foveo_outbound_events,
)

logger = logging.getLogger(__name__)


@celery_app.task(
    name="app.tasks.foveo.deliver_outbound_events",
    autoretry_for=(RetryableFoveoOutboundError,),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=8,
)
def deliver_foveo_outbound_events() -> dict:
    """POST pending collection lifecycle events to Foveo."""
    with Session(sync_engine) as db:
        result = deliver_pending_foveo_outbound_events(db)
        logger.info("Foveo outbound delivery finished: %s", result)
        return result
