from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID
from typing import List

from app.core.database import get_db
from app.models.user import User, UserRole
from app.dependencies.auth import require_super_admin, require_vendor_with_entity
from app.schemas.vendor import VendorCreate, VendorUpdate, VendorResponse, to_vendor_response
from app.services.vendor_service import VendorService
from app.core.exceptions import ConflictError, NotFoundException

router = APIRouter()


@router.get("/me", response_model=VendorResponse)
async def get_my_vendor(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_vendor_with_entity)
):
    """Get the authenticated vendor user's vendor entity (VENDOR role only)."""
    vendor_service = VendorService(db)
    vendor = await vendor_service.get_by_id(current_user.vendor_id)
    
    if not vendor:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vendor not found"
        )
    
    return to_vendor_response(vendor)


@router.post("", response_model=VendorResponse, status_code=status.HTTP_201_CREATED)
async def create_vendor(
    vendor_data: VendorCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """Create a new vendor (SUPER_ADMIN only)."""
    vendor_service = VendorService(db)
    
    try:
        vendor = await vendor_service.create(
            name=vendor_data.name,
            email=vendor_data.email,
            password=vendor_data.password,
            first_name=vendor_data.first_name,
            last_name=vendor_data.last_name,
            standard_processing_time=vendor_data.standard_processing_time,
            description=vendor_data.description,
            logo_url=vendor_data.logo_url,
        )
        
        await db.commit()
        from app.services.email_service import run_with_email_service

        contact_name = " ".join(
            part for part in (vendor_data.first_name, vendor_data.last_name) if part
        ).strip()

        async def _notify(email_service):
            await email_service.notify_vendor_created(
                vendor,
                contact_first_name=vendor_data.first_name,
                contact_name=contact_name or vendor_data.email,
                contact_email=vendor_data.email,
                password=vendor_data.password,
            )

        background_tasks.add_task(run_with_email_service, _notify)
        vendor = await vendor_service.get_by_id(vendor.id)
        return to_vendor_response(vendor)
    except ConflictError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )


@router.get("", response_model=List[VendorResponse])
async def list_vendors(
    include_inactive: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """List all vendors (SUPER_ADMIN only)."""
    vendor_service = VendorService(db)
    vendors = await vendor_service.get_all(include_inactive=include_inactive)
    
    return [to_vendor_response(v) for v in vendors]


@router.get("/{vendor_id}", response_model=VendorResponse)
async def get_vendor(
    vendor_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """Get vendor by ID (SUPER_ADMIN only)."""
    vendor_service = VendorService(db)
    vendor = await vendor_service.get_by_id(vendor_id)
    
    if not vendor:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vendor not found"
        )
    
    return to_vendor_response(vendor)


@router.put("/{vendor_id}", response_model=VendorResponse)
async def update_vendor(
    vendor_id: UUID,
    vendor_data: VendorUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """Update vendor (SUPER_ADMIN only)."""
    vendor_service = VendorService(db)
    
    try:
        vendor = await vendor_service.update(
            vendor_id=vendor_id,
            name=vendor_data.name,
            description=vendor_data.description,
            logo_url=vendor_data.logo_url,
            standard_processing_time=vendor_data.standard_processing_time,
            is_active=vendor_data.is_active
        )
        
        await db.commit()
        vendor = await vendor_service.get_by_id(vendor_id)
        return to_vendor_response(vendor)
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        )


@router.delete("/{vendor_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vendor(
    vendor_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """Delete vendor (SUPER_ADMIN only)."""
    vendor_service = VendorService(db)
    
    try:
        await vendor_service.delete(vendor_id)
        await db.commit()
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        )
