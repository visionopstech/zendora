from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession

from typing import List

from app.core.database import get_db
from app.core.config import settings
from app.schemas.user import (
    RegistrableRole,
    RegistrableRoleOption,
    UserRegister,
    UserLogin,
    TokenResponse,
    UserResponse,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    AuthStatusResponse,
    MagicLinkRequest,
    ThirdPartyLoginRequest,
)
from app.services.auth_service import AuthService
from app.services.user_service import UserService
from app.services.third_party_auth import ThirdPartyAuthService
from app.models.user import UserRole
from app.core.exceptions import UnauthorizedError, ConflictError, PermissionDenied

router = APIRouter()


REGISTRABLE_ROLE_OPTIONS: List[RegistrableRoleOption] = [
    RegistrableRoleOption(
        value=RegistrableRole.DIRECTOR,
        label="Funeral home director",
        description=(
            "Runs a funeral home workspace. A super admin assigns you to a funeral "
            "home after signup; until then funeral-home features are unavailable."
        ),
    ),
    RegistrableRoleOption(
        value=RegistrableRole.FAMILY_ADMIN,
        label="Family admin",
        description="Manages a family's gift collection.",
    ),
    RegistrableRoleOption(
        value=RegistrableRole.VISITOR,
        label="Visitor",
        description="Browses published gift collections and buys gifts.",
    ),
    RegistrableRoleOption(
        value=RegistrableRole.VENDOR,
        label="Vendor",
        description="Supplies gifts. A super admin links you to a vendor entity after signup.",
    ),
]


@router.get("/registrable-roles", response_model=List[RegistrableRoleOption])
async def list_registrable_roles():
    """
    List the roles a new account may choose at registration.
    
    SUPER_ADMIN is never registrable and is therefore not returned.
    """
    return REGISTRABLE_ROLE_OPTIONS


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(
    registration: UserRegister,
    db: AsyncSession = Depends(get_db)
):
    """
    Register a new user account with a self-selected role.
    
    Any role except SUPER_ADMIN can be chosen; see GET /auth/registrable-roles.
    The account is active immediately and a JWT access token is returned. A
    director has no funeral home until a super admin assigns one.
    """
    auth_service = AuthService(db)
    
    try:
        user, token = await auth_service.register_user(
            email=registration.email,
            password=registration.password,
            first_name=registration.first_name,
            last_name=registration.last_name,
            role=UserRole(registration.role.value)
        )
        
        await db.commit()
        
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            user=UserResponse.model_validate(user)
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


@router.post("/login", response_model=TokenResponse)
async def login(
    credentials: UserLogin,
    db: AsyncSession = Depends(get_db)
):
    """
    Login with email and password.
    
    Returns JWT access token.
    """
    auth_service = AuthService(db)
    
    try:
        user, token = await auth_service.login_with_password(
            credentials.email,
            credentials.password
        )
        
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            user=UserResponse.model_validate(user)
        )
    except UnauthorizedError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e)
        )


FORGOT_PASSWORD_MESSAGE = (
    "If the email exists, a password reset link has been sent"
)


@router.post(
    "/forgot-password",
    response_model=AuthStatusResponse,
    response_model_exclude_none=True,
)
async def forgot_password(
    request: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db)
):
    """
    Request a password reset email.

    Always returns the same success message so callers cannot probe whether
    an email is registered. The reset link is emailed when the account exists
    and is active.
    """
    auth_service = AuthService(db)
    user_service = UserService(db)

    user = await user_service.get_by_email(request.email)
    token = None
    if user and user.is_active:
        token = auth_service.generate_password_reset_token(user)
        display_name = user.display_name or "there"
        reset_url = f"{settings.frontend_url}/reset-password?token={token}"
        from app.services.email_service import run_with_email_service

        reset_email = user.email
        reset_role = getattr(user, "role", None)
        reset_first_name = getattr(user, "first_name", None)

        async def _notify(email_service):
            await email_service.send_password_reset_email(
                reset_email,
                display_name,
                reset_url,
                role=reset_role,
                account_email=reset_email,
                first_name_value=reset_first_name,
            )

        background_tasks.add_task(run_with_email_service, _notify)

    response = AuthStatusResponse(message=FORGOT_PASSWORD_MESSAGE)
    if token and not settings.is_production:
        response.debug_token = token
    return response


@router.post("/reset-password", response_model=AuthStatusResponse)
async def reset_password(
    request: ResetPasswordRequest,
    db: AsyncSession = Depends(get_db)
):
    """
    Set a new password using a token from the reset email.
    """
    auth_service = AuthService(db)

    try:
        await auth_service.reset_password(request.token, request.password)
        await db.commit()
        return AuthStatusResponse(
            message="Password has been reset successfully",
        )
    except UnauthorizedError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e)
        )
    except PermissionDenied as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e)
        )


@router.post("/magic-link/request")
async def request_magic_link(
    request: MagicLinkRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db)
):
    """
    Request a magic link to be sent to the email.
    
    In production, this would send an email with the magic link.
    For MVP, we return the token directly.
    """
    auth_service = AuthService(db)
    user_service = UserService(db)
    
    # Check if user exists
    user = await user_service.get_by_email(request.email)
    if not user:
        # For security, don't reveal if email exists
        return {
            "message": "If the email exists, a magic link has been sent",
            "status": "success"
        }
    
    # Generate magic link token
    token = auth_service.generate_magic_link_token(request.email)
    
    # TODO: Send email with magic link via SendGrid
    # For now, return the token directly for testing
    # background_tasks.add_task(send_magic_link_email, request.email, token)
    
    return {
        "message": "Magic link sent successfully",
        "status": "success",
        # Remove this in production!
        "debug_token": token
    }


@router.get("/magic-link/verify", response_model=TokenResponse)
async def verify_magic_link(
    token: str,
    db: AsyncSession = Depends(get_db)
):
    """
    Verify magic link token and return JWT access token.
    """
    auth_service = AuthService(db)
    
    try:
        user, access_token = await auth_service.verify_magic_link_token(token)
        
        return TokenResponse(
            access_token=access_token,
            token_type="bearer",
            user=UserResponse.model_validate(user)
        )
    except UnauthorizedError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e)
        )


@router.post("/redirect-login", response_model=TokenResponse)
async def redirect_login(
    request: ThirdPartyLoginRequest,
    db: AsyncSession = Depends(get_db)
):
    """
    Login using third-party redirect token.
    
    This endpoint:
    1. Verifies the token with the third-party provider
    2. Auto-creates user if not exists
    3. Returns JWT access token
    """
    auth_service = AuthService(db)
    user_service = UserService(db)
    third_party_service = ThirdPartyAuthService()
    
    try:
        # Verify token with third-party provider
        user_info = await third_party_service.verify_and_get_user_info(request.token)
        
        # Check if user exists
        user = await user_service.get_by_email(user_info.email)
        
        # Auto-create user if not exists
        if not user:
            user = await user_service.create_user(
                email=user_info.email,
                password=None,  # No password for third-party users
                role=UserRole.VISITOR,  # Default to visitor
                first_name=user_info.first_name,
                last_name=user_info.last_name,
            )
            await db.commit()
        
        # Create JWT token
        token = auth_service.create_token_for_user(user)
        
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            user=UserResponse.model_validate(user)
        )
        
    except UnauthorizedError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e)
        )
