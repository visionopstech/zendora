import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from httpx import ASGITransport, AsyncClient
from passlib.hash import django_pbkdf2_sha256
from sqlalchemy.sql.elements import BinaryExpression, BindParameter, BooleanClauseList

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.api.integrations_foveo import require_foveo_sync_secret, sync_foveo
from app.core.config import settings
from app.core.security import hash_password, verify_password
from app.models.foveo_sync_event import FoveoSyncEvent
from app.models.funeral_home import FuneralHome
from app.models.gift_collection import GiftCollection, GiftCollectionStatus
from app.models.user import User, UserRole
from app.schemas.foveo_sync import (
    FoveoAddress,
    FoveoCollectionBlock,
    FoveoEntityStatus,
    FoveoEventType,
    FoveoFamilyBlock,
    FoveoFuneralHomeBlock,
    FoveoSyncRequest,
    FoveoUserBlock,
)
from app.services.auth_service import AuthService
from app.services.default_gift_collection_service import DefaultGiftCollectionService
from app.services.foveo_sync_service import FoveoSyncService
from app.services.gift_collection_service import (
    GiftCollectionService,
    MAX_PUBLISHED_PER_DIRECTOR,
)
from app.services.user_management_service import UserManagementService
from app.services.user_service import UserService
from app.utils.foveo import is_placeholder_email

DJANGO_HASH = django_pbkdf2_sha256.hash("foveo-password")
FOVEO_SECRET = "test-foveo-secret"


def _column_key(expr):
    key = getattr(expr, "key", None)
    if key:
        return key
    clauses = getattr(expr, "clauses", None)
    if clauses is not None:
        for clause in clauses:
            found = _column_key(clause)
            if found:
                return found
    for attr in ("clause_expr", "element", "orig"):
        inner = getattr(expr, attr, None)
        if inner is not None and inner is not expr:
            found = _column_key(inner)
            if found:
                return found
    return None


def _bind_value(expr):
    if isinstance(expr, BindParameter):
        return expr.value
    return getattr(expr, "value", expr)


def _extract_filters(clause):
    filters = {}

    def walk(node):
        if node is None:
            return
        if isinstance(node, BooleanClauseList):
            for child in node.clauses:
                walk(child)
            return
        if isinstance(node, BinaryExpression):
            key = _column_key(node.left)
            if key:
                filters[key] = _bind_value(node.right)

    walk(clause)
    return filters


class FakeResult:
    def __init__(self, row=None):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class _FakeNested:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    def __init__(self):
        self.users = []
        self.funeral_homes = []
        self.events = []
        self.collections = []

    def begin_nested(self):
        return _FakeNested()

    def add(self, obj):
        if isinstance(obj, User) and obj not in self.users:
            if obj.id is None:
                obj.id = uuid4()
            self.users.append(obj)
        elif isinstance(obj, FuneralHome) and obj not in self.funeral_homes:
            if obj.id is None:
                obj.id = uuid4()
            self.funeral_homes.append(obj)
        elif isinstance(obj, FoveoSyncEvent) and obj not in self.events:
            self.events.append(obj)

    async def flush(self):
        for user in self.users:
            if user.id is None:
                user.id = uuid4()
        for home in self.funeral_homes:
            if home.id is None:
                home.id = uuid4()

    async def commit(self):
        return None

    async def refresh(self, _obj):
        return None

    async def execute(self, stmt):
        entity = stmt.column_descriptions[0]["entity"]
        filters = _extract_filters(stmt.whereclause)
        if entity is User:
            collection = self.users
        elif entity is FuneralHome:
            collection = self.funeral_homes
        elif entity is FoveoSyncEvent:
            collection = self.events
        else:
            collection = []

        matches = []
        for obj in collection:
            if _matches(obj, filters):
                matches.append(obj)
        return FakeResult(matches[0] if matches else None)


def _matches(obj, filters) -> bool:
    for key, expected in filters.items():
        actual = getattr(obj, key, None)
        if key == "email" and isinstance(actual, str) and isinstance(expected, str):
            if actual.lower() != expected.lower():
                return False
        elif actual != expected:
            return False
    return True


def _home_block(**kwargs):
    data = dict(
        foveo_id=45,
        name="Acme Funeral Home",
        email="info@acme.com",
        phone="+15555550100",
        address=FoveoAddress(
            street="1 Main St",
            city="Austin",
            state="TX",
            zip_code="78701",
            country="USA",
        ),
        is_active=True,
    )
    data.update(kwargs)
    return FoveoFuneralHomeBlock(**data)


def _director_block(**kwargs):
    data = dict(
        foveo_user_id=10,
        email="director@acme.com",
        first_name="Pat",
        last_name="Lee",
        password_hash=DJANGO_HASH,
        is_active=True,
    )
    data.update(kwargs)
    return FoveoUserBlock(**data)


def _family_block(**kwargs):
    data = dict(
        foveo_user_id=12,
        email="family@example.com",
        first_name="Sam",
        last_name="River",
        password_hash=DJANGO_HASH,
        is_active=True,
        deceased_first_name="Jordan",
        deceased_last_name="River",
        address=FoveoAddress(
            street="9 Oak Ave",
            city="Austin",
            state="TX",
            zip_code="78702",
            country="USA",
        ),
    )
    data.update(kwargs)
    return FoveoFamilyBlock(**data)


def _payload(**kwargs):
    data = dict(
        event_id=uuid4(),
        event=FoveoEventType.STREAM_CREATED,
        foveo_stream_id=123,
        funeral_home=_home_block(),
        main_director=_director_block(),
    )
    data.update(kwargs)
    return FoveoSyncRequest(**data)


class FakeCollectionService(GiftCollectionService):
    """In-memory collections; keeps the real limit and slug logic."""

    def __init__(self, store, homes=()):
        super().__init__(db=None)
        self.store = store
        self.homes = homes

    async def is_main_director(self, director_id):
        return any(home.director_id == director_id for home in self.homes)

    async def get_by_foveo_stream_id(self, foveo_stream_id):
        return next((c for c in self.store if c.foveo_stream_id == foveo_stream_id), None)

    async def get_published_by_family_admin(self, family_admin_id):
        return next(
            (
                c
                for c in self.store
                if c.family_admin_id == family_admin_id
                and c.status == GiftCollectionStatus.PUBLISHED.value
            ),
            None,
        )

    async def count_by_director(self, director_id, status=None):
        return len(
            [
                c
                for c in self.store
                if c.director_id == director_id and (status is None or c.status == status)
            ]
        )

    async def is_slug_available(self, public_slug):
        return all(c.public_slug != public_slug for c in self.store)

    async def create_from_default_collection(self, **kwargs):
        default_data = kwargs.get("default_collection_data") or {}
        overrides = kwargs.get("overrides") or {}
        override_fields = kwargs.get("override_fields") or set()
        title = (
            overrides.get("title")
            if "title" in override_fields
            else default_data.get("title")
        )
        collection = GiftCollection(
            id=uuid4(),
            family_admin_id=kwargs["family_admin_id"],
            director_id=kwargs["director_id"],
            funeral_home_id=kwargs["funeral_home_id"],
            source_default_collection_id=kwargs["source_default_collection_id"],
            public_slug=kwargs["public_slug"],
            title=title,
            status=GiftCollectionStatus.PUBLISHED.value,
        )
        self.store.append(collection)
        return collection


class FakeDefaultService(DefaultGiftCollectionService):
    def __init__(self, available):
        super().__init__(db=None)
        self.available = available

    async def resolve_for_user(self, user, active_only=True, load_products=True):
        return list(self.available)

    async def get_by_id(self, default_collection_id, load_products=False):
        return next((d for d in self.available if d.id == default_collection_id), None)

    async def is_applicable_to_user(self, user, default_collection):
        return default_collection in self.available


def _default_collection(**kwargs):
    data = dict(
        id=uuid4(),
        is_active=True,
        collection_title="In loving memory",
        collection_description="Send flowers",
        logo_url=None,
        header_image_url=None,
        primary_color=None,
        secondary_color=None,
        delivery_address=None,
        products=[],
    )
    data.update(kwargs)
    return SimpleNamespace(**data)


def _service(with_default=True):
    service = FoveoSyncService(FakeSession())
    service.collections = FakeCollectionService(
        service.db.collections, service.db.funeral_homes
    )
    service.defaults = FakeDefaultService(
        [_default_collection()] if with_default else []
    )
    return service


def test_django_hash_verifies_and_bcrypt_still_works():
    assert verify_password("foveo-password", DJANGO_HASH)
    assert not verify_password("wrong-password", DJANGO_HASH)
    bcrypt_hash = hash_password("zendora-password")
    assert bcrypt_hash.startswith("$2")
    assert verify_password("zendora-password", bcrypt_hash)


def test_placeholder_email_detection():
    domains = ["foveo.org"]
    assert is_placeholder_email("family_abcde@foveo.org", domains)
    assert is_placeholder_email("tukios_nok@foveo.org", domains)
    assert not is_placeholder_email("staff@foveo.org", domains)
    assert not is_placeholder_email("family_abcde@example.com", domains)


@pytest.mark.asyncio
async def test_require_secret_missing_is_503(monkeypatch):
    monkeypatch.setattr("app.api.integrations_foveo.settings.foveo_sync_secret", None)
    with pytest.raises(HTTPException) as exc:
        await require_foveo_sync_secret(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="x")
        )
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_require_secret_bad_token_is_401(monkeypatch):
    monkeypatch.setattr("app.api.integrations_foveo.settings.foveo_sync_secret", FOVEO_SECRET)
    with pytest.raises(HTTPException) as exc:
        await require_foveo_sync_secret(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="nope")
        )
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_require_secret_accepts_matching_token(monkeypatch):
    monkeypatch.setattr("app.api.integrations_foveo.settings.foveo_sync_secret", FOVEO_SECRET)
    await require_foveo_sync_secret(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=FOVEO_SECRET)
    )


@pytest.mark.asyncio
async def test_sync_creates_funeral_home_directors_and_family():
    service = _service()
    payload = _payload(
        stream_director=_director_block(
            foveo_user_id=11, email="stream@acme.com", first_name="Alex"
        ),
        family=_family_block(),
    )
    result = await service.sync(payload)

    assert result.funeral_home.status == FoveoEntityStatus.CREATED
    assert result.main_director.status == FoveoEntityStatus.CREATED
    assert result.stream_director.status == FoveoEntityStatus.CREATED
    assert result.family.status == FoveoEntityStatus.CREATED

    home = service.db.funeral_homes[0]
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    stream = next(u for u in service.db.users if u.foveo_user_id == 11)
    family = next(u for u in service.db.users if u.foveo_user_id == 12)

    assert home.director_id == main.id
    assert stream.funeral_home_id == home.id
    assert stream.id != home.director_id
    assert family.role == UserRole.FAMILY_ADMIN.value
    assert family.director_id == stream.id
    assert family.password_hash == DJANGO_HASH
    assert verify_password("foveo-password", family.password_hash)


@pytest.mark.asyncio
async def test_update_by_foveo_user_id():
    service = _service()
    first = await service.sync(_payload(event_id=uuid4()))
    second = await service.sync(
        _payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            main_director=_director_block(first_name="Patricia"),
        )
    )
    assert first.main_director.status == FoveoEntityStatus.CREATED
    assert second.main_director.status == FoveoEntityStatus.UPDATED
    assert second.main_director.id == first.main_director.id
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    assert main.first_name == "Patricia"


@pytest.mark.asyncio
async def test_preexisting_email_is_skipped_and_left_unchanged():
    service = _service()
    existing = User(
        id=uuid4(),
        email="director@acme.com",
        password_hash=hash_password("local-password"),
        first_name="Local",
        last_name="Owner",
        role=UserRole.DIRECTOR.value,
        is_active=True,
        foveo_user_id=None,
    )
    original_hash = existing.password_hash
    service.db.users.append(existing)

    result = await service.sync(_payload())
    assert result.main_director.status == FoveoEntityStatus.SKIPPED_EXISTING_USER
    assert result.main_director.id == existing.id
    assert existing.foveo_user_id is None
    assert existing.password_hash == original_hash
    assert existing.first_name == "Local"
    assert service.db.funeral_homes[0].director_id != existing.id


@pytest.mark.asyncio
async def test_email_collision_on_linked_user_is_conflict():
    service = _service()
    await service.sync(_payload())
    other = User(
        id=uuid4(),
        email="taken@acme.com",
        role=UserRole.VISITOR.value,
        is_active=True,
    )
    service.db.users.append(other)

    result = await service.sync(
        _payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            main_director=_director_block(email="taken@acme.com"),
        )
    )
    assert result.main_director.status == FoveoEntityStatus.CONFLICT
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    assert main.email == "director@acme.com"
    assert other.email == "taken@acme.com"
    assert other.foveo_user_id is None


@pytest.mark.asyncio
async def test_unlinked_main_director_is_not_replaced():
    service = _service()
    native = User(
        id=uuid4(),
        email="native@acme.com",
        role=UserRole.DIRECTOR.value,
        is_active=True,
        foveo_user_id=None,
    )
    home = FuneralHome(
        id=uuid4(),
        name="Acme Funeral Home",
        foveo_funeral_home_id=45,
        director_id=native.id,
        is_active=True,
    )
    service.db.users.append(native)
    service.db.funeral_homes.append(home)

    result = await service.sync(_payload(event=FoveoEventType.FUNERAL_HOME_UPDATED))
    assert result.main_director.status == FoveoEntityStatus.CONFLICT
    assert home.director_id == native.id
    created = next(u for u in service.db.users if u.foveo_user_id == 10)
    assert created.id != native.id


@pytest.mark.asyncio
async def test_funeral_home_updated_ignores_stream_people():
    service = _service()
    result = await service.sync(
        _payload(
            event=FoveoEventType.FUNERAL_HOME_UPDATED,
            foveo_stream_id=None,
            stream_director=_director_block(foveo_user_id=11, email="stream@acme.com"),
            family=_family_block(),
        )
    )
    assert result.funeral_home.status == FoveoEntityStatus.CREATED
    assert result.main_director.status == FoveoEntityStatus.CREATED
    assert result.stream_director is None
    assert result.family is None
    assert len(service.db.users) == 1


@pytest.mark.asyncio
async def test_replacing_stream_director_does_not_deactivate_previous():
    service = _service()
    first = await service.sync(
        _payload(
            stream_director=_director_block(
                foveo_user_id=11, email="first-stream@acme.com"
            )
        )
    )
    second = await service.sync(
        _payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            stream_director=_director_block(
                foveo_user_id=99, email="second-stream@acme.com"
            ),
        )
    )
    previous = next(u for u in service.db.users if u.foveo_user_id == 11)
    current = next(u for u in service.db.users if u.foveo_user_id == 99)
    assert previous.is_active is True
    assert previous.id == first.stream_director.id
    assert current.id == second.stream_director.id
    assert current.id != previous.id


@pytest.mark.asyncio
async def test_placeholder_family_skipped_then_created_with_real_email():
    service = _service()
    skipped = await service.sync(
        _payload(family=_family_block(email="family_abcde@foveo.org"))
    )
    assert skipped.family.status == FoveoEntityStatus.SKIPPED_PLACEHOLDER_EMAIL
    assert skipped.family.id is None
    assert all(u.foveo_user_id != 12 for u in service.db.users)

    created = await service.sync(
        _payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            family=_family_block(email="real.family@example.com"),
        )
    )
    assert created.family.status == FoveoEntityStatus.CREATED
    family = next(u for u in service.db.users if u.foveo_user_id == 12)
    assert family.email == "real.family@example.com"


@pytest.mark.asyncio
async def test_later_stream_overwrites_family_deceased_name():
    service = _service()
    await service.sync(_payload(family=_family_block(deceased_first_name="Jordan")))
    await service.sync(
        _payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            family=_family_block(deceased_first_name="Taylor"),
        )
    )
    family = next(u for u in service.db.users if u.foveo_user_id == 12)
    assert family.deceased_first_name == "Taylor"
    assert len([u for u in service.db.users if u.role == UserRole.FAMILY_ADMIN.value]) == 1


@pytest.mark.asyncio
async def test_user_updated_does_not_create():
    service = _service()
    result = await service.sync(
        _payload(
            event=FoveoEventType.USER_UPDATED,
            foveo_stream_id=None,
            funeral_home=None,
            main_director=_director_block(),
        )
    )
    assert result.main_director.status == FoveoEntityStatus.SKIPPED
    assert service.db.users == []


@pytest.mark.asyncio
async def test_user_updated_updates_linked_password():
    service = _service()
    await service.sync(_payload())
    new_hash = django_pbkdf2_sha256.hash("new-foveo-password")
    result = await service.sync(
        _payload(
            event_id=uuid4(),
            event=FoveoEventType.USER_UPDATED,
            foveo_stream_id=None,
            funeral_home=None,
            main_director=_director_block(password_hash=new_hash),
        )
    )
    assert result.main_director.status == FoveoEntityStatus.UPDATED
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    assert main.password_hash == new_hash
    assert verify_password("new-foveo-password", main.password_hash)


@pytest.mark.asyncio
async def test_user_sync_preserves_password_reset_in_zendora():
    service = _service()
    await service.sync(_payload())
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    main.password_hash = hash_password("locally-reset-password")

    incoming_hash = django_pbkdf2_sha256.hash("later-foveo-password")
    await service.sync(
        _payload(
            event_id=uuid4(),
            event=FoveoEventType.USER_UPDATED,
            foveo_stream_id=None,
            funeral_home=None,
            main_director=_director_block(password_hash=incoming_hash),
        )
    )

    assert verify_password("locally-reset-password", main.password_hash)
    assert not verify_password("later-foveo-password", main.password_hash)


@pytest.mark.asyncio
async def test_unusable_django_password_stored_as_null():
    service = _service()
    await service.sync(_payload(main_director=_director_block(password_hash="!")))
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    assert main.password_hash is None


@pytest.mark.asyncio
async def test_same_foveo_user_as_main_and_stream_stays_main():
    service = _service()
    director = _director_block()
    result = await service.sync(_payload(main_director=director, stream_director=director))
    assert result.main_director.status == FoveoEntityStatus.CREATED
    assert result.stream_director.status == FoveoEntityStatus.UNCHANGED
    assert result.main_director.id == result.stream_director.id
    assert len(service.db.users) == 1
    home = service.db.funeral_homes[0]
    assert home.director_id == result.main_director.id


@pytest.mark.asyncio
async def test_replayed_event_id_returns_stored_result():
    service = _service()
    payload = _payload(family=_family_block())
    first = await service.sync(payload)
    user_count = len(service.db.users)
    second = await service.sync(payload)
    assert second.model_dump() == first.model_dump()
    assert len(service.db.users) == user_count
    assert len(service.db.events) == 1


@pytest.mark.asyncio
async def test_endpoint_replays_and_commits(monkeypatch):
    monkeypatch.setattr("app.api.integrations_foveo.settings.foveo_sync_secret", FOVEO_SECRET)
    db = FakeSession()
    payload = _payload()
    first = await sync_foveo(payload, db)
    second = await sync_foveo(payload, db)
    assert first.funeral_home.status == FoveoEntityStatus.CREATED
    assert second.funeral_home.id == first.funeral_home.id
    assert len(db.events) == 1


@pytest.mark.asyncio
async def test_endpoint_queues_postal_code_enrichment_after_sync(monkeypatch):
    from app.api import integrations_foveo as foveo_api

    monkeypatch.setattr(foveo_api.settings, "google_geocoding_api_key", "google-key")
    monkeypatch.setattr(foveo_api.settings, "google_geocoding_default_country", "US")
    queued = []
    monkeypatch.setattr(
        foveo_api.enrich_foveo_address,
        "delay",
        lambda *args: queued.append(args),
    )

    payload = _payload(
        funeral_home=_home_block(address=FoveoAddress(zip_code="78701")),
    )
    result = await sync_foveo(payload, FakeSession())

    assert queued == [
        ("funeral_home", str(result.funeral_home.id), "78701", "US"),
    ]


@pytest.mark.asyncio
async def test_endpoint_succeeds_when_address_enrichment_cannot_be_queued(monkeypatch):
    from app.api import integrations_foveo as foveo_api

    monkeypatch.setattr(foveo_api.settings, "google_geocoding_api_key", "google-key")

    def fail_to_queue(*_args):
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(foveo_api.enrich_foveo_address, "delay", fail_to_queue)

    payload = _payload(
        funeral_home=_home_block(address=FoveoAddress(zip_code="78701")),
    )
    result = await sync_foveo(payload, FakeSession())

    assert result.funeral_home.status == FoveoEntityStatus.CREATED


def test_family_postal_code_enrichment_is_queued(monkeypatch):
    from app.api import integrations_foveo as foveo_api
    from app.schemas.foveo_sync import FoveoSyncEntityResult, FoveoSyncResponse

    monkeypatch.setattr(foveo_api.settings, "google_geocoding_api_key", "google-key")
    queued = []
    monkeypatch.setattr(
        foveo_api.enrich_foveo_address,
        "delay",
        lambda *args: queued.append(args),
    )
    family_id = uuid4()
    payload = _payload(
        family=_family_block(
            address=FoveoAddress(zip_code="K1A 0B1", country="CA")
        )
    )
    result = FoveoSyncResponse(
        family=FoveoSyncEntityResult(
            status=FoveoEntityStatus.CREATED,
            id=family_id,
        )
    )

    foveo_api._enqueue_address_enrichment(payload, result)

    assert queued == [("family", str(family_id), "K1A 0B1", "CA")]


@pytest.mark.asyncio
async def test_password_change_allowed_for_linked_user():
    user = SimpleNamespace(
        id=uuid4(),
        email="director@acme.com",
        password_hash=DJANGO_HASH,
        foveo_user_id=10,
    )
    service = UserService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=user)
    await service.update_password(user.id, "new-password")
    assert verify_password("new-password", user.password_hash)


@pytest.mark.asyncio
async def test_linked_user_can_change_own_password():
    user = SimpleNamespace(
        id=uuid4(),
        email="director@acme.com",
        password_hash=DJANGO_HASH,
        foveo_user_id=10,
    )
    service = UserService(AsyncMock())
    service.get_by_id = AsyncMock(return_value=user)

    await service.change_own_password(
        user.id,
        current_password="foveo-password",
        new_password="new-password",
    )

    assert verify_password("new-password", user.password_hash)
    assert not verify_password("foveo-password", user.password_hash)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "current_role",
    [
        UserRole.DIRECTOR,
        UserRole.FAMILY_ADMIN,
        UserRole.VENDOR,
        UserRole.SUPER_ADMIN,
    ],
)
async def test_admin_password_update_allowed_for_linked_users(current_role):
    user = SimpleNamespace(
        id=uuid4(),
        email="director@acme.com",
        password_hash=DJANGO_HASH,
        foveo_user_id=10,
        role=current_role.value,
        is_active=True,
        director_id=None,
        funeral_home_id=None,
        vendor_id=None,
        first_name="Pat",
        last_name="Lee",
        deceased_first_name=None,
        deceased_last_name=None,
    )
    db = AsyncMock()
    result = AsyncMock()
    result.scalar_one_or_none = lambda: None
    db.execute = AsyncMock(return_value=result)
    service = UserManagementService(db)
    service.get_by_id = AsyncMock(return_value=user)

    await service.update(user_id=user.id, password="new-password")

    assert user.role == current_role.value
    assert verify_password("new-password", user.password_hash)
    assert not verify_password("foveo-password", user.password_hash)
    db.flush.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("actor_type", "target_type", "password", "expected_status"),
    [
        ("super_admin", "family", "new-password", 204),
        ("main_director", "family", "new-password", 204),
        ("assigned_director", "family", "new-password", 204),
        ("other_director", "family", "new-password", 403),
        ("outside_main_director", "family", "new-password", 403),
        ("unassigned_director", "family", "new-password", 403),
        ("family", "family", "new-password", 403),
        ("super_admin", "director", "new-password", 404),
        ("super_admin", "missing", "new-password", 404),
        ("super_admin", "family", "short", 422),
    ],
)
async def test_family_password_endpoint_scope(
    monkeypatch, actor_type, target_type, password, expected_status
):
    from app.core.database import get_db
    from app.dependencies.auth import get_current_user
    from app.main import app

    sync = _service()
    await sync.sync(
        _payload(
            family=_family_block(),
            stream_director=_director_block(foveo_user_id=11, email="stream@acme.com"),
        )
    )
    main, assigned, family = (
        next(u for u in sync.db.users if u.foveo_user_id == foveo_id)
        for foveo_id in (10, 11, 12)
    )
    main.funeral_home = sync.db.funeral_homes[0]
    assert family.director_id == assigned.id
    outside_home_id = uuid4()
    outside_main_id = uuid4()
    actors = {
        "super_admin": SimpleNamespace(role=UserRole.SUPER_ADMIN.value),
        "main_director": main,
        "assigned_director": assigned,
        "other_director": SimpleNamespace(
            id=uuid4(), role=UserRole.DIRECTOR.value, funeral_home_id=main.funeral_home_id
        ),
        "outside_main_director": SimpleNamespace(
            id=outside_main_id,
            role=UserRole.DIRECTOR.value,
            funeral_home_id=outside_home_id,
            funeral_home=SimpleNamespace(director_id=outside_main_id),
        ),
        "unassigned_director": SimpleNamespace(
            id=assigned.id, role=UserRole.DIRECTOR.value, funeral_home_id=None
        ),
        "family": family,
    }

    async def override_db():
        return sync.db

    async def override_current_user():
        return actors[actor_type]

    monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, override_current_user)
    target_id = {"family": family.id, "director": main.id, "missing": uuid4()}[target_type]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.patch(
            f"/api/families/{target_id}/password", json={"new_password": password}
        )

    assert response.status_code == expected_status
    assert main.password_hash == DJANGO_HASH
    if expected_status == 204:
        assert response.content == b""
        assert verify_password(password, family.password_hash)
        assert not verify_password("foveo-password", family.password_hash)
    else:
        assert family.password_hash == DJANGO_HASH


@pytest.mark.asyncio
async def test_admin_password_update_for_linked_family_survives_sync():
    sync = _service()
    await sync.sync(_payload(family=_family_block()))
    family = next(u for u in sync.db.users if u.foveo_user_id == 12)
    service = UserManagementService(sync.db)

    await service.update(user_id=family.id, password="managed-zendora-password")
    local_hash = family.password_hash

    sync_result = await sync.sync(
        _payload(
            event=FoveoEventType.USER_UPDATED,
            foveo_stream_id=None,
            funeral_home=None,
            main_director=None,
            family=_family_block(
                first_name="Updated in Foveo",
                password_hash=django_pbkdf2_sha256.hash("changed-in-foveo"),
            ),
        )
    )

    assert sync_result.family.status == FoveoEntityStatus.UPDATED
    assert family.foveo_user_id == 12
    assert family.password_hash == local_hash
    assert verify_password("managed-zendora-password", family.password_hash)


@pytest.mark.asyncio
async def test_reset_password_allowed_for_linked_user():
    user = SimpleNamespace(
        id=uuid4(),
        email="director@acme.com",
        password_hash=DJANGO_HASH,
        is_active=True,
        foveo_user_id=10,
    )
    service = AuthService(AsyncMock())
    service.user_service.get_by_id = AsyncMock(return_value=user)

    async def update_password(_user_id, new_password):
        user.password_hash = hash_password(new_password)
        return user

    service.user_service.update_password = AsyncMock(side_effect=update_password)
    token = service.generate_password_reset_token(user)
    updated = await service.reset_password(token, "new-password")
    assert verify_password("new-password", updated.password_hash)


@pytest.mark.asyncio
async def test_forgot_password_emails_foveo_linked_user(monkeypatch):
    from fastapi import BackgroundTasks

    from app.api import auth as auth_api
    from app.schemas.user import ForgotPasswordRequest

    user = SimpleNamespace(
        id=uuid4(),
        email="director@acme.com",
        is_active=True,
        foveo_user_id=10,
        display_name="Pat Lee",
        password_hash=DJANGO_HASH,
    )

    async def get_by_email(self, _email):
        return user

    monkeypatch.setattr(auth_api.UserService, "get_by_email", get_by_email)
    monkeypatch.setattr(auth_api.settings, "environment", "development")
    tasks = BackgroundTasks()
    result = await auth_api.forgot_password(
        ForgotPasswordRequest(email=user.email),
        background_tasks=tasks,
        db=AsyncMock(),
    )
    assert result.debug_token is not None
    assert len(tasks.tasks) == 1


# ---------------------------------------------------------------------------
# Stream -> gift collection
# ---------------------------------------------------------------------------


def _stream_payload(**kwargs):
    data = dict(
        stream_director=_director_block(
            foveo_user_id=11, email="stream@acme.com", first_name="Alex"
        ),
        family=_family_block(),
    )
    data.update(kwargs)
    return _payload(**data)


@pytest.mark.asyncio
async def test_stream_creates_collection_from_default_with_title_slug():
    service = _service()
    default = service.defaults.available[0]
    result = await service.sync(_stream_payload())

    assert result.collection.status == FoveoEntityStatus.CREATED
    assert result.collection.public_slug == "jordan-river"
    page = f"{settings.frontend_url.rstrip('/')}/w/jordan-river"
    assert result.collection.preview_link == page
    assert result.collection.embed_url == page
    collection = service.db.collections[0]
    stream = next(u for u in service.db.users if u.foveo_user_id == 11)
    family = next(u for u in service.db.users if u.foveo_user_id == 12)
    assert collection.id == result.collection.id
    assert collection.foveo_stream_id == 123
    assert collection.family_admin_id == family.id
    assert collection.director_id == stream.id
    assert collection.funeral_home_id == service.db.funeral_homes[0].id
    assert collection.source_default_collection_id == default.id
    assert collection.public_slug == "jordan-river"


@pytest.mark.asyncio
async def test_collection_slugs_are_random_and_valid_without_title():
    from app.schemas.gift_collection import PUBLIC_SLUG_PATTERN

    service = _service()
    slugs = {await service.collections.generate_unique_public_slug() for _ in range(20)}
    assert len(slugs) == 20
    assert all(PUBLIC_SLUG_PATTERN.fullmatch(s) and 3 <= len(s) <= 100 for s in slugs)


@pytest.mark.asyncio
async def test_collection_slug_from_title_and_suffix_on_collision():
    from app.schemas.gift_collection import PUBLIC_SLUG_PATTERN

    service = _service()
    first = await service.collections.generate_unique_public_slug(from_title="Jordan-River")
    assert first == "jordan-river"

    service.db.collections.append(
        GiftCollection(
            id=uuid4(),
            family_admin_id=uuid4(),
            public_slug="jordan-river",
            title="Taken",
            status=GiftCollectionStatus.PUBLISHED.value,
        )
    )
    second = await service.collections.generate_unique_public_slug(from_title="Jordan-River")
    assert second.startswith("jordan-river-")
    assert len(second) == len("jordan-river-") + 1
    assert PUBLIC_SLUG_PATTERN.fullmatch(second)
    assert second != first


@pytest.mark.asyncio
async def test_same_stream_again_is_unchanged_not_duplicated():
    service = _service()
    first = await service.sync(_stream_payload())
    second = await service.sync(
        _stream_payload(event_id=uuid4(), event=FoveoEventType.STREAM_UPDATED)
    )
    assert second.collection.status == FoveoEntityStatus.UNCHANGED
    assert second.collection.id == first.collection.id
    assert second.collection.public_slug == first.collection.public_slug
    assert len(service.db.collections) == 1


@pytest.mark.asyncio
async def test_replaced_stream_director_moves_the_collection():
    service = _service()
    await service.sync(_stream_payload())
    result = await service.sync(
        _stream_payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            stream_director=_director_block(foveo_user_id=30, email="new@acme.com"),
            family=_family_block(),
        )
    )
    new_director = next(u for u in service.db.users if u.foveo_user_id == 30)
    assert result.collection.status == FoveoEntityStatus.UPDATED
    assert service.db.collections[0].director_id == new_director.id
    assert len(service.db.collections) == 1


@pytest.mark.asyncio
async def test_null_stream_director_falls_back_to_main_director():
    service = _service()
    await service.sync(_stream_payload())
    stream = next(u for u in service.db.users if u.foveo_user_id == 11)
    assert service.db.collections[0].director_id == stream.id

    result = await service.sync(
        _stream_payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            stream_director=None,
        )
    )
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    family = next(u for u in service.db.users if u.foveo_user_id == 12)
    assert result.stream_director is None
    assert result.collection.status == FoveoEntityStatus.UPDATED
    assert service.db.collections[0].director_id == main.id
    assert family.director_id == main.id
    assert len(service.db.collections) == 1


@pytest.mark.asyncio
async def test_null_stream_director_removes_main_director_from_collection():
    service = _service()
    await service.sync(_stream_payload())
    await service.sync(
        _stream_payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            stream_director=None,
        )
    )
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    assert service.db.collections[0].director_id == main.id

    result = await service.sync(
        _stream_payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            stream_director=None,
        )
    )
    family = next(u for u in service.db.users if u.foveo_user_id == 12)
    assert result.collection.status == FoveoEntityStatus.UPDATED
    assert service.db.collections[0].director_id is None
    assert family.director_id is None

    again = await service.sync(
        _stream_payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            stream_director=None,
        )
    )
    assert again.collection.status == FoveoEntityStatus.UNCHANGED
    assert service.db.collections[0].director_id is None


@pytest.mark.asyncio
async def test_omitted_stream_director_on_update_keeps_director():
    service = _service()
    await service.sync(_stream_payload())
    original = service.db.collections[0].director_id

    payload = _stream_payload(event_id=uuid4(), event=FoveoEventType.STREAM_UPDATED)
    data = payload.model_dump(exclude={"stream_director"})
    result = await service.sync(FoveoSyncRequest(**data))

    assert result.collection.status in {
        FoveoEntityStatus.UPDATED,
        FoveoEntityStatus.UNCHANGED,
    }
    assert service.db.collections[0].director_id is not None
    assert original is not None


@pytest.mark.asyncio
async def test_main_director_is_exempt_from_collection_limits():
    service = _service()
    await service.sync(_payload())
    main = next(u for u in service.db.users if u.foveo_user_id == 10)
    for index in range(MAX_PUBLISHED_PER_DIRECTOR):
        service.db.collections.append(
            GiftCollection(
                id=uuid4(),
                family_admin_id=uuid4(),
                director_id=main.id,
                public_slug=f"seed-{index}",
                status=GiftCollectionStatus.PUBLISHED.value,
            )
        )
    await service.collections.assert_director_capacity(main.id)

    result = await service.sync(_stream_payload(stream_director=None))
    assert result.collection.status == FoveoEntityStatus.CREATED


@pytest.mark.asyncio
async def test_family_with_published_collection_is_conflict():
    service = _service()
    await service.sync(_stream_payload(foveo_stream_id=123))
    second = await service.sync(
        _stream_payload(event_id=uuid4(), foveo_stream_id=124)
    )
    assert second.collection.status == FoveoEntityStatus.CONFLICT
    assert second.collection.id == service.db.collections[0].id
    assert second.collection.public_slug == service.db.collections[0].public_slug
    assert len(service.db.collections) == 1


@pytest.mark.asyncio
async def test_stream_collection_owned_by_other_family_is_not_reassigned():
    service = _service()
    await service.sync(_stream_payload())
    result = await service.sync(
        _stream_payload(
            event_id=uuid4(),
            event=FoveoEventType.STREAM_UPDATED,
            family=_family_block(foveo_user_id=99, email="other@example.com"),
        )
    )
    original = service.db.collections[0]
    other = next(u for u in service.db.users if u.foveo_user_id == 99)
    assert result.collection.status == FoveoEntityStatus.CONFLICT
    assert result.collection.id == original.id
    assert original.family_admin_id != other.id


@pytest.mark.asyncio
async def test_director_draft_collections_do_not_block_new_collection():
    service = _service()
    director_id = uuid4()
    for index in range(MAX_PUBLISHED_PER_DIRECTOR + 2):
        service.db.collections.append(
            GiftCollection(
                id=uuid4(),
                family_admin_id=uuid4(),
                director_id=director_id,
                public_slug=f"seed-{index}",
                status=GiftCollectionStatus.DRAFT.value,
            )
        )
    stream_director = _director_block(foveo_user_id=11, email="stream@acme.com")
    await service.sync(_payload(stream_director=stream_director))
    stream = next(u for u in service.db.users if u.foveo_user_id == 11)
    for collection in service.db.collections:
        collection.director_id = stream.id

    result = await service.sync(
        _stream_payload(event_id=uuid4(), stream_director=stream_director)
    )
    assert result.collection.status == FoveoEntityStatus.CREATED
    assert len(service.db.collections) == MAX_PUBLISHED_PER_DIRECTOR + 3


@pytest.mark.asyncio
async def test_director_published_limit_blocks_new_collection():
    service = _service()
    stream_director = _director_block(foveo_user_id=11, email="stream@acme.com")
    await service.sync(_payload(stream_director=stream_director))
    stream = next(u for u in service.db.users if u.foveo_user_id == 11)
    for index in range(MAX_PUBLISHED_PER_DIRECTOR):
        service.db.collections.append(
            GiftCollection(
                id=uuid4(),
                family_admin_id=uuid4(),
                director_id=stream.id,
                public_slug=f"seed-{index}",
                status=GiftCollectionStatus.PUBLISHED.value,
            )
        )
    result = await service.sync(
        _stream_payload(event_id=uuid4(), stream_director=stream_director)
    )
    assert result.collection.status == FoveoEntityStatus.CONFLICT
    assert "published" in result.collection.detail
    assert len(service.db.collections) == MAX_PUBLISHED_PER_DIRECTOR


@pytest.mark.asyncio
async def test_no_default_collection_skips_collection_but_keeps_users():
    service = _service(with_default=False)
    result = await service.sync(_stream_payload())
    assert result.family.status == FoveoEntityStatus.CREATED
    assert result.collection.status == FoveoEntityStatus.SKIPPED
    assert result.collection.id is None
    assert result.collection.public_slug is None
    assert result.collection.preview_link is None
    assert result.collection.embed_url is None
    assert service.db.collections == []


@pytest.mark.asyncio
async def test_requested_default_collection_is_used_when_applicable():
    service = _service()
    chosen = _default_collection(collection_title="Chosen")
    service.defaults.available.append(chosen)
    result = await service.sync(
        _stream_payload(collection=FoveoCollectionBlock(default_collection_id=chosen.id))
    )
    assert result.collection.status == FoveoEntityStatus.CREATED
    assert service.db.collections[0].source_default_collection_id == chosen.id
    assert service.db.collections[0].title == "Jordan-River"


@pytest.mark.asyncio
async def test_collection_title_from_foveo_overrides_deceased_name():
    service = _service()
    result = await service.sync(
        _stream_payload(collection=FoveoCollectionBlock(title="From Foveo"))
    )
    assert result.collection.status == FoveoEntityStatus.CREATED
    assert service.db.collections[0].title == "From Foveo"
    assert service.db.collections[0].public_slug == "from-foveo"


@pytest.mark.asyncio
async def test_collection_title_uses_deceased_name_when_present():
    service = _service()
    result = await service.sync(_stream_payload())
    assert result.collection.status == FoveoEntityStatus.CREATED
    assert service.db.collections[0].title == "Jordan-River"
    assert service.db.collections[0].public_slug == "jordan-river"


@pytest.mark.asyncio
async def test_collection_title_falls_back_to_default_when_deceased_name_empty():
    service = _service()
    result = await service.sync(
        _stream_payload(
            family=_family_block(deceased_first_name=None, deceased_last_name=None)
        )
    )
    assert result.collection.status == FoveoEntityStatus.CREATED
    assert service.db.collections[0].title == "In loving memory"
    assert service.db.collections[0].public_slug == "in-loving-memory"


@pytest.mark.asyncio
async def test_collection_slug_gets_random_suffix_when_title_slug_taken():
    service = _service()
    first = await service.sync(_stream_payload(foveo_stream_id=201))
    assert first.collection.public_slug == "jordan-river"

    second = await service.sync(
        _stream_payload(
            event_id=uuid4(),
            foveo_stream_id=202,
            family=_family_block(foveo_user_id=22, email="family2@example.com"),
        )
    )
    assert second.collection.status == FoveoEntityStatus.CREATED
    assert second.collection.public_slug.startswith("jordan-river-")
    assert len(second.collection.public_slug) == len("jordan-river-") + 1
    assert second.collection.public_slug != first.collection.public_slug


@pytest.mark.asyncio
async def test_requested_default_collection_not_available_is_skipped():
    service = _service()
    result = await service.sync(
        _stream_payload(collection=FoveoCollectionBlock(default_collection_id=uuid4()))
    )
    assert result.collection.status == FoveoEntityStatus.SKIPPED
    assert service.db.collections == []


@pytest.mark.asyncio
async def test_placeholder_family_skips_collection():
    service = _service()
    result = await service.sync(
        _stream_payload(family=_family_block(email="family_abcde@foveo.org"))
    )
    assert result.family.status == FoveoEntityStatus.SKIPPED_PLACEHOLDER_EMAIL
    assert result.collection.status == FoveoEntityStatus.SKIPPED
    assert service.db.collections == []


@pytest.mark.asyncio
async def test_missing_stream_id_skips_collection():
    service = _service()
    result = await service.sync(
        _stream_payload(event=FoveoEventType.MANUAL, foveo_stream_id=None)
    )
    assert result.family.status == FoveoEntityStatus.CREATED
    assert result.collection.status == FoveoEntityStatus.SKIPPED
    assert service.db.collections == []


@pytest.mark.asyncio
async def test_no_family_means_no_collection_block():
    service = _service()
    result = await service.sync(_payload())
    assert result.collection is None


@pytest.mark.asyncio
async def test_funeral_home_updated_never_creates_collection():
    service = _service()
    result = await service.sync(
        _stream_payload(event=FoveoEventType.FUNERAL_HOME_UPDATED, foveo_stream_id=None)
    )
    assert result.collection is None
    assert service.db.collections == []


@pytest.mark.asyncio
async def test_replayed_event_does_not_create_second_collection():
    service = _service()
    payload = _stream_payload()
    first = await service.sync(payload)
    second = await service.sync(payload)
    assert second.model_dump() == first.model_dump()
    assert len(service.db.collections) == 1


@pytest.mark.asyncio
async def test_stream_sync_does_not_reactivate_inactive_collection():
    service = _service()
    await service.sync(_stream_payload())
    collection = service.db.collections[0]
    collection.status = GiftCollectionStatus.DRAFT.value
    original_id = collection.id

    result = await service.sync(
        _stream_payload(event_id=uuid4(), event=FoveoEventType.STREAM_UPDATED)
    )

    assert result.collection.id == original_id
    assert service.db.collections[0].id == original_id
    assert service.db.collections[0].status == GiftCollectionStatus.DRAFT.value
    assert len(service.db.collections) == 1


@pytest.mark.asyncio
async def test_resync_after_delete_creates_new_collection():
    service = _service()
    first = await service.sync(_stream_payload())
    original_id = first.collection.id
    service.db.collections.clear()

    second = await service.sync(
        _stream_payload(event_id=uuid4(), event=FoveoEventType.STREAM_UPDATED)
    )

    assert second.collection.status == FoveoEntityStatus.CREATED
    assert second.collection.id != original_id
    assert len(service.db.collections) == 1
    assert service.db.collections[0].id == second.collection.id
    assert service.db.collections[0].foveo_stream_id == 123


