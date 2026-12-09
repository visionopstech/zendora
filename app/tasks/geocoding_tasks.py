import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import sync_engine
from app.models.funeral_home import FuneralHome
from app.models.user import User
from app.services.google_geocoding_service import (
    GoogleGeocodingError,
    RetryableGoogleGeocodingError,
    geocode_postal_code,
)

logger = logging.getLogger(__name__)

_ADDRESS_MODELS = {
    "funeral_home": FuneralHome,
    "family": User,
}


@celery_app.task(
    name="app.tasks.geocoding.enrich_foveo_address",
    autoretry_for=(RetryableGoogleGeocodingError,),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=5,
)
def enrich_foveo_address(
    entity_type: str,
    entity_id: str,
    postal_code: str,
    country: str | None = None,
) -> dict:
    """Geocode and persist a Foveo address outside the API process."""
    if not settings.google_geocoding_api_key:
        logger.warning("Skipping Foveo address enrichment: Google API key is unset")
        return {"status": "disabled"}

    model = _ADDRESS_MODELS.get(entity_type)
    if model is None:
        raise ValueError(f"Unsupported address entity type: {entity_type}")

    try:
        geocoded = geocode_postal_code(
            postal_code,
            country or settings.google_geocoding_default_country,
        )
    except RetryableGoogleGeocodingError:
        raise
    except GoogleGeocodingError as exc:
        logger.warning(
            "Google could not geocode %s address %s: %s",
            entity_type,
            entity_id,
            exc,
        )
        return {"status": "failed"}

    if geocoded is None:
        logger.info("No Google address found for postal code %s", postal_code)
        return {"status": "not_found"}

    with Session(sync_engine) as db:
        entity = db.execute(
            select(model).where(model.id == UUID(entity_id)).with_for_update()
        ).scalar_one_or_none()
        if entity is None:
            return {"status": "missing"}

        current_address = entity.address or {}
        current_postal_code = current_address.get("zip_code")
        if not _same_postal_code(current_postal_code, postal_code):
            logger.info(
                "Ignoring stale address task for %s %s: postal code changed",
                entity_type,
                entity_id,
            )
            return {"status": "stale"}

        enriched_address = _merge_address(current_address, geocoded)
        if enriched_address == current_address:
            return {"status": "unchanged"}

        entity.address = enriched_address
        db.commit()
        return {"status": "updated"}


def _merge_address(current: dict, geocoded: dict) -> dict:
    """Use Google for missing fields without replacing explicit Foveo values."""
    merged = dict(geocoded)
    merged.update(
        {
            key: value
            for key, value in current.items()
            if value is not None and (not isinstance(value, str) or value.strip())
        }
    )
    return merged


def _same_postal_code(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False

    def normalize(value: str) -> str:
        return "".join(character for character in value.upper() if character.isalnum())

    return normalize(left) == normalize(right)
