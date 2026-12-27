from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ConflictError, NotFoundException, PermissionDenied
from app.dependencies.auth import (
    require_director,
    require_super_admin_or_funeral_home_admin,
)
from app.models.user import User, UserRole
from app.schemas.common import PaginatedResponse, PaginationParams
from app.schemas.user import (
    DirectorCreate,
    DirectorManagementUpdate,
    DirectorStatisticsResponse,
    DirectorStatusUpdate,
    UserResponse,
)
from app.services.director_scope import is_main_director
from app.services.director_statistics_service import DirectorStatisticsService
from app.services.director_status_service import DirectorStatusService
from app.services.foveo_outbound_service import enqueue_foveo_outbound_delivery
from app.services.user_management_service import UserManagementService

router = APIRouter()


def _assert_can_manage_director(actor: User, target: User) -> None:
    """Restrict director management to super admins and the target home's admin."""

    if target.role != UserRole.DIRECTOR.value:
        raise NotFoundException("Director not found")
    if actor.role == UserRole.SUPER_ADMIN.value:
        return
    if (
        actor.role == UserRole.DIRECTOR.value
        and is_main_director(actor)
        and actor.funeral_home_id is not None
        and target.funeral_home_id == actor.funeral_home_id
    ):
        return
    raise PermissionDenied(
        "You can only manage directors in your funeral home"
    )


@router.get(
    "/director/statistics",
    response_model=DirectorStatisticsResponse,
    response_model_exclude_none=True,
)
async def get_director_statistics(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_director),
):
    """
    Director dashboard statistics.

    Main directors see funeral-home totals, sales, and aggregate commissions.
    Other directors see their own counts and personal commission.
    """
    service = DirectorStatisticsService(db)
    return DirectorStatisticsResponse.model_validate(
        await service.get_statistics(current_user)
    )


@router.get("/directors", response_model=PaginatedResponse[UserResponse])
async def list_directors(
    funeral_home_id: UUID | None = Query(
        None,
        description="Filter by funeral home (SUPER_ADMIN only)",
    ),
    include_inactive: bool = Query(False),
    search: str | None = Query(None),
    pagination: PaginationParams = Depends(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_or_funeral_home_admin),
):
    """List directors globally for super admins or within the admin's funeral home."""

    scoped_funeral_home_id = (
        funeral_home_id
        if current_user.role == UserRole.SUPER_ADMIN.value
        else current_user.funeral_home_id
    )
    service = UserManagementService(db)
    directors, total = await service.get_all(
        role=UserRole.DIRECTOR,
        funeral_home_id=scoped_funeral_home_id,
        include_inactive=include_inactive,
        search=search,
        offset=pagination.offset,
        limit=pagination.limit,
    )
    return PaginatedResponse.build(
        items=[UserResponse.model_validate(director) for director in directors],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.post(
    "/directors",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_director(
    payload: DirectorCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_or_funeral_home_admin),
):
    """Create a director in the funeral home admin's own home."""

    funeral_home_id = (
        payload.funeral_home_id
        if current_user.role == UserRole.SUPER_ADMIN.value
        else current_user.funeral_home_id
    )
    if (
        current_user.role != UserRole.SUPER_ADMIN.value
        and payload.funeral_home_id is not None
        and payload.funeral_home_id != current_user.funeral_home_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only create directors in your funeral home",
        )

    service = UserManagementService(db)
    try:
        director = await service.create(
            email=payload.email,
            password=payload.password,
            role=UserRole.DIRECTOR,
            first_name=payload.first_name,
            last_name=payload.last_name,
            funeral_home_id=funeral_home_id,
        )
        await db.commit()
        from app.services.email_service import run_with_email_service

        async def _notify(email_service):
            await email_service.notify_director_created(director, payload.password)

        background_tasks.add_task(run_with_email_service, _notify)
        return UserResponse.model_validate(director)
    except ConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except NotFoundException as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except PermissionDenied as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))


@router.get("/directors/{user_id}", response_model=UserResponse)
async def get_director(
    user_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_or_funeral_home_admin),
):
    """Get one director that the funeral home admin may manage."""

    service = UserManagementService(db)
    director = await service.get_by_id(user_id)
    if not director:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Director not found",
        )
    try:
        _assert_can_manage_director(current_user, director)
        return UserResponse.model_validate(director)
    except NotFoundException as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except PermissionDenied as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))


@router.put("/directors/{user_id}", response_model=UserResponse)
async def update_director(
    user_id: UUID,
    payload: DirectorManagementUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_or_funeral_home_admin),
):
    """Update a director's profile and active status."""

    service = UserManagementService(db)
    director = await service.get_by_id(user_id)
    if not director:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Director not found",
        )

    try:
        _assert_can_manage_director(current_user, director)
        if payload.is_active is not None:
            await DirectorStatusService(db).set_active(
                actor=current_user,
                target_user_id=user_id,
                is_active=payload.is_active,
            )
        director = await service.update(
            user_id=user_id,
            email=payload.email,
            first_name=payload.first_name,
            last_name=payload.last_name,
            password=payload.password,
        )
        await db.commit()
        return UserResponse.model_validate(director)
    except NotFoundException as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except PermissionDenied as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))


@router.patch("/directors/{user_id}/status", response_model=UserResponse)
async def update_director_status(
    user_id: UUID,
    payload: DirectorStatusUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_or_funeral_home_admin),
):
    """
    Activate or deactivate a director.

    Super admins may change any non-main director. A main director may change
    other directors on their own funeral home.
    """
    service = DirectorStatusService(db)

    try:
        user = await service.set_active(
            actor=current_user,
            target_user_id=user_id,
            is_active=payload.is_active,
        )
        await db.commit()
        return UserResponse.model_validate(user)
    except NotFoundException as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except PermissionDenied as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))


@router.delete("/directors/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_director(
    user_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_or_funeral_home_admin),
):
    """
    Delete a director account.

    Super admins may delete any director. A main director may delete other
    non-main directors on their own funeral home.
    """
    service = UserManagementService(db)

    try:
        await service.delete_director(user_id, actor=current_user)
        await db.commit()
        enqueue_foveo_outbound_delivery()
    except NotFoundException as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except PermissionDenied as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
