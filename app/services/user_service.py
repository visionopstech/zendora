from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from uuid import UUID
from typing import Optional
import secrets

from app.models.user import User, UserRole
from app.core.security import hash_password, verify_password
from app.core.exceptions import NotFoundException, UnauthorizedError


class UserService:
    """Service for user-related operations."""
    
    def __init__(self, db: AsyncSession):
        self.db = db
    
    def _user_options(self):
        return [
            selectinload(User.funeral_home),
            selectinload(User.directed_funeral_home),
        ]
    
    async def get_by_id(self, user_id: UUID) -> Optional[User]:
        """Get user by ID."""
        result = await self.db.execute(
            select(User).options(*self._user_options()).where(User.id == user_id)
        )
        return result.scalar_one_or_none()
    
    async def get_by_email(self, email: str) -> Optional[User]:
        """Get user by email."""
        result = await self.db.execute(
            select(User).options(*self._user_options()).where(User.email == email)
        )
        return result.scalar_one_or_none()
    
    async def create_user(
        self,
        email: str,
        password: Optional[str],
        role: UserRole,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        director_id: Optional[UUID] = None,
        funeral_home_id: Optional[UUID] = None,
        vendor_id: Optional[UUID] = None,
        deceased_first_name: Optional[str] = None,
        deceased_last_name: Optional[str] = None,
        address: Optional[dict] = None,
    ) -> User:
        """Create a new user."""
        password_hash = hash_password(password) if password else None
        
        user = User(
            email=email,
            password_hash=password_hash,
            first_name=first_name,
            last_name=last_name,
            role=role.value if isinstance(role, UserRole) else role,
            director_id=director_id,
            funeral_home_id=funeral_home_id,
            vendor_id=vendor_id,
            deceased_first_name=deceased_first_name,
            deceased_last_name=deceased_last_name,
            address=address,
            is_active=True
        )
        
        self.db.add(user)
        await self.db.flush()
        await self.db.refresh(user)
        
        return await self.get_by_id(user.id)
    
    async def authenticate(self, email: str, password: str) -> Optional[User]:
        """Authenticate user with email and password."""
        user = await self.get_by_email(email)
        
        if not user or not user.password_hash:
            return None
        
        if not verify_password(password, user.password_hash):
            return None
        
        if not user.is_active:
            return None
        
        return user
    
    async def update_password(self, user_id: UUID, new_password: str) -> User:
        """Update user password."""
        user = await self.get_by_id(user_id)
        if not user:
            raise NotFoundException("User not found")

        user.password_hash = hash_password(new_password)
        await self.db.flush()
        await self.db.refresh(user)
        
        return user

    async def change_own_password(
        self,
        user_id: UUID,
        current_password: Optional[str],
        new_password: str,
    ) -> User:
        """Verify the current password, then set a new local password."""

        user = await self.get_by_id(user_id)
        if not user:
            raise NotFoundException("User not found")

        if user.password_hash and (
            not current_password
            or not verify_password(current_password, user.password_hash)
        ):
            raise UnauthorizedError("Current password is incorrect")

        user.password_hash = hash_password(new_password)
        await self.db.flush()
        await self.db.refresh(user)
        return user
    
    def generate_password(self, length: int = 12) -> str:
        """Generate a random password."""
        alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!@#$%^&*"
        return ''.join(secrets.choice(alphabet) for _ in range(length))
    
    async def create_family_admin_with_director(
        self,
        email: str,
        first_name: str,
        last_name: str,
        director_id: Optional[UUID] = None,
        funeral_home_id: Optional[UUID] = None,
        deceased_first_name: Optional[str] = None,
        deceased_last_name: Optional[str] = None,
        address: Optional[dict] = None,
    ) -> tuple[User, str]:
        """
        Create a family admin user with a generated password.

        Director and funeral home are optional so a SUPER_ADMIN can create an
        unassigned family. Returns the user and the plain text password.
        """
        password = self.generate_password()
        
        user = await self.create_user(
            email=email,
            password=password,
            role=UserRole.FAMILY_ADMIN.value,
            first_name=first_name,
            last_name=last_name,
            director_id=director_id,
            funeral_home_id=funeral_home_id,
            deceased_first_name=deceased_first_name,
            deceased_last_name=deceased_last_name,
            address=address,
        )
        
        return user, password
    
    async def get_director_family_admins(self, director_id: UUID) -> list[User]:
        """Get all family admins belonging to a director."""
        result = await self.db.execute(
            select(User).options(*self._user_options()).where(
                User.director_id == director_id,
                User.role == UserRole.FAMILY_ADMIN.value
            )
        )
        return list(result.scalars().all())
