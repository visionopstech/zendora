from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status, Query
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID
from typing import Optional

from app.core.database import get_db
from app.models.user import User, UserRole
from app.dependencies.auth import (
    get_current_user,
    require_super_admin,
    require_super_admin_or_funeral_home_admin,
)
from app.services.director_scope import director_can_read_family, is_main_director
from app.schemas.common import PaginatedResponse, PaginationParams
from app.schemas.user import (
    AuthStatusResponse,
    PasswordChangeRequest,
    ProfileUpdate,
    UserCreate,
    UserManagementUpdate,
    UserResponse,
)
from app.services.foveo_outbound_service import enqueue_foveo_outbound_delivery
from app.services.user_management_service import UserManagementService
from app.services.user_service import UserService
from app.core.exceptions import (
    ConflictError,
    NotFoundException,
    PermissionDenied,
    UnauthorizedError,
)

router = APIRouter()


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    user_data: UserCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """
    Create a new user (SUPER_ADMIN only).
    
    - FAMILY_ADMIN users may omit director_id
    - VENDOR users must have a vendor_id
    - Password must be at least 8 characters
    """
    user_service = UserManagementService(db)
    
    try:
        user = await user_service.create(
            email=user_data.email,
            password=user_data.password,
            role=user_data.role,
            first_name=user_data.first_name,
            last_name=user_data.last_name,
            director_id=user_data.director_id,
            funeral_home_id=user_data.funeral_home_id,
            vendor_id=user_data.vendor_id,
            deceased_first_name=user_data.deceased_first_name,
            deceased_last_name=user_data.deceased_last_name,
        )
        
        await db.commit()
        from app.services.email_service import run_with_email_service

        user_id = user.id
        user_role = user.role
        user_password = user_data.password

        async def _notify(email_service):
            from app.services.user_service import UserService

            loaded = await UserService(email_service.db).get_by_id(user_id)
            if not loaded:
                return
            if user_role == UserRole.DIRECTOR.value:
                await email_service.notify_director_created(loaded, user_password)
            elif user_role == UserRole.VENDOR.value:
                await email_service.notify_vendor_user_created(loaded, user_password)
            elif user_role == UserRole.FAMILY_ADMIN.value:
                await email_service.send_family_admin_credentials_email(loaded, user_password)

        background_tasks.add_task(run_with_email_service, _notify)
        return UserResponse.model_validate(user)
    except ConflictError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )
    except (NotFoundException, PermissionDenied) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )


@router.get("", response_model=PaginatedResponse[UserResponse])
async def list_users(
    role: Optional[UserRole] = Query(None, description="Filter by role"),
    funeral_home_id: Optional[UUID] = Query(None, description="Filter by funeral home (SUPER_ADMIN)"),
    unassigned: Optional[bool] = Query(
        None,
        description="True returns users with no funeral home, e.g. directors awaiting assignment",
    ),
    search: Optional[str] = Query(None, description="Search email, first name and last name"),
    include_inactive: bool = False,
    pagination: PaginationParams = Depends(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    List users with role-based filtering.
    
    - SUPER_ADMIN: all users, filterable by role, funeral home and assignment state
    - DIRECTOR: only their own family admins
    - FAMILY_ADMIN / VENDOR: only themselves
    """
    user_service = UserManagementService(db)
    
    if current_user.role == UserRole.SUPER_ADMIN.value:
        users, total = await user_service.get_all(
            role=role,
            include_inactive=include_inactive,
            funeral_home_id=funeral_home_id,
            unassigned=unassigned,
            search=search,
            offset=pagination.offset,
            limit=pagination.limit,
        )
        return PaginatedResponse.build(
            items=[UserResponse.model_validate(user) for user in users],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )
    
    if current_user.role == UserRole.DIRECTOR.value:
        if role == UserRole.DIRECTOR:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Use the funeral home admin Directors API to list directors"
                ),
            )
        if is_main_director(current_user) and current_user.funeral_home_id:
            users = await user_service.get_funeral_home_family_admins(
                current_user.funeral_home_id
            )
        else:
            users = await user_service.get_director_family_admins(current_user.id)
        return PaginatedResponse.build(
            items=[UserResponse.model_validate(user) for user in users],
            total=len(users),
            page=1,
            page_size=max(len(users), 1),
        )
    
    if current_user.role in {UserRole.FAMILY_ADMIN.value, UserRole.VENDOR.value}:
        return PaginatedResponse.build(
            items=[UserResponse.model_validate(current_user)],
            total=1,
            page=1,
            page_size=1,
        )
    
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to list users"
    )


@router.patch("/me", response_model=UserResponse)
async def update_my_profile(
    user_data: ProfileUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Update the authenticated user's own profile.

    Allows any authenticated user to update their first and last name.
    """
    user_service = UserManagementService(db)
    user = await user_service.update(
        user_id=current_user.id,
        first_name=user_data.first_name,
        last_name=user_data.last_name,
    )
    await db.commit()
    return UserResponse.model_validate(user)


@router.patch("/me/password", response_model=AuthStatusResponse)
async def change_my_password(
    payload: PasswordChangeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Change the authenticated user's own password."""

    service = UserService(db)
    try:
        await service.change_own_password(
            user_id=current_user.id,
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
        await db.commit()
        return AuthStatusResponse(message="Password updated successfully")
    except UnauthorizedError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        )


@router.get("/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get user by ID.
    
    - SUPER_ADMIN: Can view any user
    - DIRECTOR: Can only view their assigned family admins
    - FAMILY_ADMIN / VENDOR: Can only view their own profile
    """
    user_service = UserManagementService(db)
    user = await user_service.get_by_id(user_id)
    
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    if current_user.role == UserRole.SUPER_ADMIN.value:
        return UserResponse.model_validate(user)
    
    if current_user.role == UserRole.DIRECTOR.value:
        if user.id == current_user.id:
            return UserResponse.model_validate(user)
        if user.role == UserRole.FAMILY_ADMIN.value and director_can_read_family(
            current_user, user
        ):
            return UserResponse.model_validate(user)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only view your assigned family admins"
        )
    
    if current_user.role in {UserRole.FAMILY_ADMIN.value, UserRole.VENDOR.value}:
        if user.id == current_user.id:
            return UserResponse.model_validate(user)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only view your own profile"
        )
    
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to view this user"
    )


@router.put("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: UUID,
    user_data: UserManagementUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """
    Update user (SUPER_ADMIN only).
    
    - Can update email, first_name, last_name, role, is_active, director_id, funeral_home_id,
      vendor_id, deceased names and password
    - For Foveo-linked users, only family admins who remain family admins can receive a new password
    - Email must be unique
    - FAMILY_ADMIN users may have no director_id; sending director_id null unassigns it
    """
    user_service = UserManagementService(db)
    
    try:
        user = await user_service.update(
            user_id=user_id,
            email=user_data.email,
            first_name=user_data.first_name,
            last_name=user_data.last_name,
            role=user_data.role,
            is_active=user_data.is_active,
            director_id=user_data.director_id,
            funeral_home_id=user_data.funeral_home_id,
            vendor_id=user_data.vendor_id,
            deceased_first_name=user_data.deceased_first_name,
            deceased_last_name=user_data.deceased_last_name,
            password=user_data.password,
            director_id_provided="director_id" in user_data.model_fields_set,
        )
        
        await db.commit()
        
        return UserResponse.model_validate(user)
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        )
    except ConflictError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )
    except PermissionDenied as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin_or_funeral_home_admin)
):
    """
    Delete a user.

    Super admins may delete any user, including main directors. A main
    director may delete other non-main directors on their funeral home.

    WARNING: This is a hard delete and will cascade to related records.
    """
    user_service = UserManagementService(db)
    
    try:
        await user_service.delete(user_id, actor=current_user)
        await db.commit()
        enqueue_foveo_outbound_delivery()
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        )
    except ConflictError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )
    except PermissionDenied as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e)
        )
