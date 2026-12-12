import logging
from hmac import compare_digest
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import ValidationError
from app.schemas.foveo_sync import (
    FoveoEntityStatus,
    FoveoSyncRequest,
    FoveoSyncResponse,
)
from app.services.foveo_sync_service import FoveoSyncService
from app.tasks.geocoding_tasks import enrich_foveo_address

router = APIRouter()
_bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)


async def require_foveo_sync_secret(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> None:
    """Shared secret in env. Integration is off until FOVEO_SYNC_SECRET is set."""
    if not settings.foveo_sync_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Foveo integration is not configured",
        )
    token = credentials.credentials if credentials else ""
    if not credentials or credentials.scheme.lower() != "bearer" or not compare_digest(
        token, settings.foveo_sync_secret
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token",
        )


@router.post("/sync", response_model=FoveoSyncResponse)
async def sync_foveo(
    payload: FoveoSyncRequest,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_foveo_sync_secret),
) -> FoveoSyncResponse:
    """
    Inbound Foveo push. Do not log the body — it contains password hashes.
    """
    service = FoveoSyncService(db)
    try:
        result = await service.sync(payload)
        await db.commit()
        _enqueue_address_enrichment(payload, result)
        return result
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.message,
        ) from exc


def _enqueue_address_enrichment(
    payload: FoveoSyncRequest, result: FoveoSyncResponse
) -> None:
    """Queue Google lookups after the Foveo database transaction commits."""
    if not settings.google_geocoding_api_key:
        return

    candidates = (
        ("funeral_home", payload.funeral_home, result.funeral_home),
        ("family", payload.family, result.family),
    )
    for entity_type, block, entity_result in candidates:
        address = block.address if block is not None else None
        if (
            address is None
            or not address.zip_code
            or entity_result is None
            or entity_result.id is None
            or entity_result.status
            not in {
                FoveoEntityStatus.CREATED,
                FoveoEntityStatus.UPDATED,
                FoveoEntityStatus.UNCHANGED,
            }
        ):
            continue
        try:
            enrich_foveo_address.delay(
                entity_type,
                str(entity_result.id),
                address.zip_code,
                address.country or settings.google_geocoding_default_country,
            )
        except Exception:
            # Geocoding is optional and runs after the sync transaction commits.
            # A broker or transport failure must not turn a successful sync into 500.
            logger.exception(
                "Failed to enqueue Foveo address enrichment for %s %s",
                entity_type,
                entity_result.id,
            )
