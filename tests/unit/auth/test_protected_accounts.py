"""Protected accounts: options, the guard member and startup checks (ADR-0031 §2, #136)."""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import AsyncIterator, Collection
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Boolean, String, event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import (
    Admin,
    BackendCapabilities,
    ConfigurationError,
    FlagAccountGuard,
    ModelUserBackend,
)
from faststudio.auth.guard import _protected_probe
from faststudio.auth.model_backend import _normalize_username
from faststudio.contrib.auth import AuthModels, DatabaseAuthBackend, normalize_username
from tests._guards import guard_of
from tests.factories.contrib_models import AUTH, ContribBase
from tests.factories.models import AdminUser, Base, DatedLogin, Operator

HASH = "not-a-password-hash"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/protected.db")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[Base.metadata.tables["admin_users"], Base.metadata.tables["operators"]],
        )
        await conn.run_sync(ContribBase.metadata.create_all)
    async with AsyncSession(engine) as session:
        session.add_all(
            [
                AdminUser(id=1, username="root", password_hash=HASH, is_admin=True),
                AdminUser(id=2, username="Kiosk", password_hash=HASH, is_admin=True),
                AdminUser(
                    id=3, username="\uff44\uff45\uff4d\uff4f", password_hash=HASH, is_admin=True
                ),
                AdminUser(id=-4, username="negative", password_hash=HASH, is_admin=True),
                Operator(uid=uuid.UUID(int=7), login="KIOSK", secret=HASH),
                Operator(uid=uuid.UUID(int=8), login="other", secret=HASH),
                AUTH.user(id=1, username="root", password_hash=HASH, is_superuser=True),
                AUTH.user(id=2, username="kiosk", password_hash=HASH),
                AUTH.user(id=3, username="staff", password_hash=HASH),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


class _Statements:
    """Count the SELECTs an engine runs."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.selects = 0
        event.listen(engine.sync_engine, "before_cursor_execute", self._count)
        self._engine = engine

    def _count(self, *args: Any) -> None:
        if str(args[2]).lstrip().upper().startswith("SELECT"):
            self.selects += 1

    def close(self) -> None:
        event.remove(self._engine.sync_engine, "before_cursor_execute", self._count)


async def _protected(engine: AsyncEngine, guard: object, ids: Collection[str]) -> Collection[str]:
    async with AsyncSession(engine) as session:
        result: Collection[str] = await guard.protected_accounts(session, ids)  # type: ignore[attr-defined]
        return result


# ------------------------------------------------------------- normalization


@pytest.mark.parametrize(
    "name",
    [
        "Admin",
        "ADMIN",
        "\uff41\uff44\uff4d\uff49\uff4e",
        "Straße",
        "ǅemo",
        "ﬁle",
        "Ⅻ",
        "İstanbul",
        "x\u0301",
    ],
)
def test_core_normalization_matches_contrib(name: str) -> None:
    assert _normalize_username(name) == normalize_username(name)


# ------------------------------------------------------------- FlagAccountGuard(protected=)


def test_flag_guard_protects_nobody_by_default() -> None:
    guard = FlagAccountGuard(AdminUser, "id", ("is_active",))
    assert hasattr(guard, "protected_accounts")


async def test_without_a_predicate_nothing_is_protected_and_nothing_is_read(
    db: AsyncEngine,
) -> None:
    guard = FlagAccountGuard(AdminUser, "id", ("is_active",))
    statements = _Statements(db)
    try:
        assert set(await _protected(db, guard, ["1", "2"])) == set()
    finally:
        statements.close()
    assert statements.selects == 0


async def test_the_predicate_runs_on_rows_loaded_in_one_query(db: AsyncEngine) -> None:
    seen: list[int] = []

    def protected(row: Any) -> bool:
        seen.append(row.id)
        return bool(row.username == "Kiosk")

    guard = FlagAccountGuard(AdminUser, "id", ("is_active",), protected=protected)
    statements = _Statements(db)
    try:
        result = await _protected(db, guard, ["1", "2", "3", "99"])
    finally:
        statements.close()
    assert set(result) == {"2"}
    assert sorted(seen) == [1, 2, 3]
    assert statements.selects == 1


async def test_an_empty_request_reads_nothing(db: AsyncEngine) -> None:
    guard = FlagAccountGuard(AdminUser, "id", ("is_active",), protected=lambda _: True)
    statements = _Statements(db)
    try:
        assert set(await _protected(db, guard, [])) == set()
    finally:
        statements.close()
    assert statements.selects == 0


async def test_negative_integer_keys_are_found(db: AsyncEngine) -> None:
    guard = FlagAccountGuard(AdminUser, "id", ("is_active",), protected=lambda _: True)
    assert set(await _protected(db, guard, ["-4"])) == {"-4"}


async def test_uuid_keys_are_found(db: AsyncEngine) -> None:
    guard = FlagAccountGuard(Operator, "uid", ("enabled",), protected=lambda _: True)
    key = str(uuid.UUID(int=7))
    assert set(await _protected(db, guard, [key])) == {key}


@pytest.mark.parametrize("raw", ["x", "1.0", " 1", "01", "+1", ""])
async def test_an_id_that_is_not_a_key_raises(db: AsyncEngine, raw: str) -> None:
    guard = FlagAccountGuard(AdminUser, "id", ("is_active",), protected=lambda _: True)
    with pytest.raises(ValueError, match="Not an account id"):
        await _protected(db, guard, [raw])


async def test_ids_come_back_as_they_were_asked_for(db: AsyncEngine) -> None:
    guard = FlagAccountGuard(Operator, "uid", ("enabled",), protected=lambda _: True)
    key = uuid.UUID(int=7)
    asked = [str(key).upper(), str(key), "{" + str(key) + "}", str(uuid.UUID(int=99))]
    assert set(await _protected(db, guard, asked)) == set(asked[:3])


class _NoCase(DeclarativeBase):
    pass


class _NoCaseAccount(_NoCase):
    __tablename__ = "nocase_accounts"

    name: Mapped[str] = mapped_column(String(50, collation="NOCASE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


async def test_a_loaded_row_no_asked_id_names_fails_closed(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/nocase.db")
    async with engine.begin() as conn:
        await conn.run_sync(_NoCase.metadata.create_all)
    async with AsyncSession(engine) as session:
        session.add(_NoCaseAccount(name="Kiosk"))
        await session.commit()
    guard = FlagAccountGuard(_NoCaseAccount, "name", ("enabled",), protected=lambda _: True)
    try:
        assert set(await _protected(engine, guard, ["Kiosk"])) == {"Kiosk"}
        with pytest.raises(ValueError, match="matches none of the ids"):
            await _protected(engine, guard, ["kiosk"])
    finally:
        await engine.dispose()


@pytest.mark.parametrize("raw", ["x", "1", ""])
async def test_an_id_that_is_not_a_uuid_key_raises(db: AsyncEngine, raw: str) -> None:
    guard = FlagAccountGuard(Operator, "uid", ("enabled",), protected=lambda _: True)
    with pytest.raises(ValueError, match="Not an account id"):
        await _protected(db, guard, [raw])


def test_no_guard_has_no_probe() -> None:
    assert _protected_probe(None) is None


async def test_a_predicate_error_propagates(db: AsyncEngine) -> None:
    def broken(row: Any) -> bool:
        raise RuntimeError

    guard = FlagAccountGuard(AdminUser, "id", ("is_active",), protected=broken)
    with pytest.raises(RuntimeError):
        await _protected(db, guard, ["1"])


@pytest.mark.parametrize("value", ["is_admin", 1, True])
def test_a_predicate_must_be_callable(value: object) -> None:
    with pytest.raises(ConfigurationError, match="protected"):
        FlagAccountGuard(AdminUser, "id", ("is_active",), protected=value)  # type: ignore[arg-type]


def test_a_predicate_must_be_synchronous() -> None:
    async def protected(row: Any) -> bool:
        return True

    with pytest.raises(ConfigurationError, match="synchronous"):
        FlagAccountGuard(AdminUser, "id", ("is_active",), protected=protected)  # type: ignore[arg-type]


def test_a_predicate_needs_a_key_type_it_can_parse() -> None:
    with pytest.raises(ConfigurationError, match="integer, UUID or string primary key"):
        FlagAccountGuard(DatedLogin, "day", (), protected=lambda _: True)
    FlagAccountGuard(DatedLogin, "day", ())  # without protected=: as before


# ------------------------------------------------------------- ModelUserBackend


#: Both backends refuse bad `protected_usernames` with the same message.
BAD_NAMES_MESSAGE = (
    r"protected_usernames must be a collection of non-empty str, such as \('demo',\)\.$"
)


@pytest.mark.parametrize("value", ["kiosk", b"kiosk", 1, None, [1], ["ok", ""], [None], ["a", 2]])
def test_model_backend_refuses_bad_protected_usernames(value: object) -> None:
    with pytest.raises(ConfigurationError, match="^ModelUserBackend: " + BAD_NAMES_MESSAGE):
        ModelUserBackend(AdminUser, protected_usernames=value)  # type: ignore[arg-type]


async def test_model_backend_protects_by_normalized_username(db: AsyncEngine) -> None:
    backend = ModelUserBackend(AdminUser, protected_usernames=("KIOSK", "demo"))
    result = await _protected(db, guard_of(backend), ["1", "2", "3", "99"])
    assert set(result) == {"2", "3"}  # "Kiosk" by case, full-width "demo" by NFKC


@pytest.mark.parametrize("names", [(), [], set(), frozenset()])
async def test_model_backend_protects_nobody_by_default(
    db: AsyncEngine, names: Collection[str]
) -> None:
    backend = ModelUserBackend(AdminUser, protected_usernames=names)
    assert set(await _protected(db, guard_of(backend), ["1", "2", "3"])) == set()


async def test_model_backend_accepts_any_collection(db: AsyncEngine) -> None:
    backend = ModelUserBackend(AdminUser, protected_usernames={"kiosk": "ignored"})
    assert set(await _protected(db, guard_of(backend), ["2"])) == {"2"}


async def test_model_backend_custom_username_column_and_uuid_keys(db: AsyncEngine) -> None:
    backend = ModelUserBackend(
        Operator,
        username_field="login",
        password_field="secret",
        is_active_field="enabled",
        is_admin_field=None,
        protected_usernames=["kiosk"],
    )
    keys = [str(uuid.UUID(int=7)), str(uuid.UUID(int=8))]
    assert set(await _protected(db, guard_of(backend), keys)) == {keys[0]}


# ------------------------------------------------------------- DatabaseAuthBackend


@pytest.mark.parametrize("value", ["kiosk", b"kiosk", 1, None, [""], [3]])
def test_database_backend_refuses_bad_protected_usernames(value: object) -> None:
    with pytest.raises(ConfigurationError, match="^DatabaseAuthBackend: " + BAD_NAMES_MESSAGE):
        DatabaseAuthBackend(AUTH, protected_usernames=value)  # type: ignore[arg-type]


async def test_database_backend_protects_by_normalized_username(db: AsyncEngine) -> None:
    backend = DatabaseAuthBackend(
        AUTH, protected_usernames=("\uff2b\uff29\uff2f\uff33\uff2b", "nobody-yet")
    )
    result = await _protected(db, guard_of(backend), ["1", "2", "3"])
    assert set(result) == {"2"}


async def test_database_backend_protects_nobody_by_default(db: AsyncEngine) -> None:
    backend = DatabaseAuthBackend(AUTH)
    assert set(await _protected(db, guard_of(backend), ["1", "2", "3"])) == set()


def test_auth_models_are_unchanged() -> None:
    assert isinstance(AUTH, AuthModels)


# ------------------------------------------------------------- startup validation


class _Wrapped:
    """A backend whose capabilities carry a given account guard."""

    def __init__(self, guard: object) -> None:
        inner = ModelUserBackend(AdminUser)
        self._inner = inner
        self.faststudio_capabilities = dataclasses.replace(
            inner.faststudio_capabilities,
            account_guard=guard,  # type: ignore[arg-type]
        )

    async def authenticate(self, request: Any, username: str, password: str) -> Any:
        return await self._inner.authenticate(request, username, password)

    async def get_user(self, request: Any, user_id: str) -> Any:
        return await self._inner.get_user(request, user_id)


class _SyncMember(FlagAccountGuard):
    def protected_accounts(  # type: ignore[override]
        self, session: AsyncSession, account_ids: Collection[str]
    ) -> Collection[str]:
        return ()


class _AttributeMember(FlagAccountGuard):
    protected_accounts = ("1",)  # type: ignore[assignment]


class _AsyncMember(FlagAccountGuard):
    async def protected_accounts(
        self, session: AsyncSession, account_ids: Collection[str]
    ) -> Collection[str]:
        return [account for account in account_ids if account == "2"]


def _admin(secret_key: str, guard: object) -> Admin:
    engine = create_async_engine("sqlite+aiosqlite://")
    return Admin(FastAPI(), engine=engine, auth_backend=_Wrapped(guard), secret_key=secret_key)


@pytest.mark.parametrize("guard_class", [_SyncMember, _AttributeMember])
def test_a_protected_accounts_member_that_is_not_a_coroutine_function_is_refused(
    secret_key: str, guard_class: type[FlagAccountGuard]
) -> None:
    guard = guard_class(AdminUser, "id", ("is_active", "is_admin"))
    with pytest.raises(ConfigurationError, match="protected_accounts"):
        _admin(secret_key, guard)


def test_a_coroutine_protected_accounts_member_is_accepted(secret_key: str) -> None:
    _admin(secret_key, _AsyncMember(AdminUser, "id", ("is_active", "is_admin")))


class _MinimalGuard:
    """An AccountGuard without the optional member: nobody is protected."""

    def guards(self, model: type[Any]) -> bool:
        return model is AdminUser

    def check_model(self, model: type[Any]) -> None:
        del model

    def protected_fields(self, model: type[Any]) -> tuple[str, ...]:
        return ()

    def admin_flag(self, model: type[Any]) -> str | None:
        return None

    def secret_fields(self, model: type[Any]) -> tuple[str, ...]:
        return ()

    async def before_write(self, session: Any, user: Any, intent: Any) -> None:
        return None


def test_a_guard_without_the_member_is_accepted(secret_key: str) -> None:
    _admin(secret_key, _MinimalGuard())


def test_capabilities_still_accept_a_guard_without_the_member() -> None:
    BackendCapabilities(account_guard=_MinimalGuard())
