"""Admins the CLI tests load with ``--app tests.integration.cli.apps:<name>``.

`DATABASE_URL` is set by the test fixtures before the CLI runs.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import ClassVar

from fastapi import FastAPI
from sqlalchemy import Engine, String, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend
from faststudio.contrib.audit import DatabaseAuditSink
from faststudio.contrib.auth import DatabaseAuthBackend
from faststudio.contrib.sessions import DatabaseSessionStore
from faststudio.sessions import InMemorySessionStore, StoreUnavailable
from faststudio.storage import LocalStorage, Storage, StorageUnavailable, Upload
from tests._stubs import StubAuthBackend
from tests.factories.contrib_models import AUDIT, AUTH, SESSIONS, Note

DATABASE_URL = ""
#: The `LocalStorage` root of the upload admins (set by the pruneuploads tests).
STORAGE_ROOT = ""
SECRET = secrets.token_urlsafe(48)


class HostBase(DeclarativeBase):
    pass


class Staff(HostBase):
    """A host user model with a required, default-less email column (as in the README)."""

    __tablename__ = "cli_staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    email: Mapped[str] = mapped_column(String(254))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=False)
    is_admin: Mapped[bool] = mapped_column(default=False)


class Doc(HostBase):
    """Two upload columns, for `pruneuploads`."""

    __tablename__ = "cli_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    photo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    manual: Mapped[str | None] = mapped_column(String(200), nullable=True)


class DocAdmin(ModelAdmin, model=Doc):
    identity = "docs"
    uploads: ClassVar = {"photo": Upload(kind="image"), "manual": Upload()}


class NoteAdmin(ModelAdmin, model=Note):
    identity = "notes"
    extra_permissions: ClassVar = {"publish": "Publish notes"}


def model_users() -> Admin:
    """ModelUserBackend over `Staff`."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=ModelUserBackend(Staff),
        secret_key=SECRET,
    )


def contrib() -> Admin:
    """contrib.auth with the users/groups/permissions admins and notes."""
    admin = Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
    )
    admin.register(NoteAdmin)
    return admin


def protected() -> Admin:
    """contrib.auth with a protected account (ADR-0031 §2): the CLI is the recovery path."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH, protected_usernames=("eve",)),
        secret_key=SECRET,
    )


#: The host's sync engine of `sync_engine` (ADR-0027): the CLI must never dispose it.
SYNC_HOSTS: list[Engine] = []


def sync_engine() -> Admin:
    """contrib.auth over a host's sync `Engine` (sync SQLite only)."""
    url = make_url(DATABASE_URL).set(drivername="sqlite+pysqlite")
    host = create_engine(url)
    SYNC_HOSTS.append(host)
    admin = Admin(FastAPI(), engine=host, auth_backend=DatabaseAuthBackend(AUTH), secret_key=SECRET)
    admin.register(NoteAdmin)
    return admin


class BrokenSink:
    """An audit sink that always fails: CLI commands that record events must fail too."""

    async def record(self, session: object, event: object) -> None:
        del session, event
        msg = "audit table is gone"
        raise RuntimeError(msg)


def audited() -> Admin:
    """contrib.auth plus the contrib.audit sink."""
    admin = Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
        audit_log=DatabaseAuditSink(AUDIT),
    )
    admin.register(NoteAdmin)
    return admin


class PruneThenFailSink(DatabaseAuditSink):
    """Prunes, then cannot record `cli:pruneaudit`: the prune must be rolled back."""

    async def record(self, session: object, event: object) -> None:
        del session, event
        msg = "audit table is read-only"
        raise RuntimeError(msg)


def audit_prune_broken() -> Admin:
    """contrib.auth with a sink that prunes but fails to record."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
        audit_log=PruneThenFailSink(AUDIT),
    )


def with_sessions() -> Admin:
    """contrib.auth with contrib.sessions and the audit log."""
    engine = create_async_engine(DATABASE_URL)
    return Admin(
        FastAPI(),
        engine=engine,
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
        audit_log=DatabaseAuditSink(AUDIT),
        session_store=DatabaseSessionStore(SESSIONS, async_sessionmaker(engine)),
    )


class DownSessionStore(InMemorySessionStore):
    async def clear_expired(self) -> int:
        msg = "store is down"
        raise StoreUnavailable(msg)


def sessions_down() -> Admin:
    """A store whose clear_expired() cannot reach its backend."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
        session_store=DownSessionStore(),
    )


def memory_sessions() -> Admin:
    """A store without `clear_expired()`."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
        session_store=InMemorySessionStore(),
    )


def audit_broken() -> Admin:
    """contrib.auth with an audit sink that always fails."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
        audit_log=BrokenSink(),
    )


def no_accounts() -> Admin:
    """A custom backend with no capabilities."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=StubAuthBackend(),
        secret_key=SECRET,
    )


not_an_admin = object()
fastapi_app = FastAPI()  # an application with no Admin mounted


def env_secret() -> Admin:
    """Reads the secret from FASTSTUDIO_SECRET_KEY (the quickstart's setup)."""
    return Admin(
        FastAPI(), engine=create_async_engine(DATABASE_URL), auth_backend=StubAuthBackend()
    )


def broken() -> Admin:
    """A factory failing with configuration in its message."""
    msg = "could not connect to postgresql://admin:hunter2@db/prod"
    raise RuntimeError(msg)


def binds_only() -> Admin:
    """contrib.auth through a session factory routed only by `binds=`."""
    from sqlalchemy.ext.asyncio import async_sessionmaker  # noqa: PLC0415

    from tests.factories.contrib_models import ContribBase  # noqa: PLC0415

    maker = async_sessionmaker(binds={ContribBase: create_async_engine(DATABASE_URL)})
    return Admin(
        FastAPI(), session_maker=maker, auth_backend=DatabaseAuthBackend(AUTH), secret_key=SECRET
    )


def host_app() -> FastAPI:
    """An application factory with one mounted Admin (like examples/basic)."""
    app = FastAPI()
    admin = Admin(
        app,
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
    )
    admin.register(NoteAdmin)
    return app


#: The same application as a module-level object; tests set it once DATABASE_URL is known.
mounted_app: FastAPI | None = None


def no_admin_app() -> FastAPI:
    """A FastAPI application without FastStudio."""
    return FastAPI()


def two_admins_app() -> FastAPI:
    """Two Admins mounted on one application: ambiguous."""
    app = FastAPI()
    for base_url in ("/admin", "/staff"):
        Admin(
            app,
            engine=create_async_engine(DATABASE_URL),
            auth_backend=StubAuthBackend(),
            secret_key=SECRET,
            base_url=base_url,
        )
    return app


def not_an_app() -> object:
    """A factory returning something else."""
    return {"app": "nope"}


def needs_arguments(database_url: str) -> Admin:
    """Not a zero-argument factory."""
    return Admin(
        FastAPI(),
        engine=create_async_engine(database_url),
        auth_backend=StubAuthBackend(),
        secret_key=SECRET,
    )


def buggy_factory() -> Admin:
    """A real factory with a bug inside: a TypeError while it runs."""
    msg = "unsupported operand type(s) for +: 'int' and 'str'"
    raise TypeError(msg)


def nested_app() -> FastAPI:
    """The admin's application mounted inside another one."""
    outer = FastAPI()
    outer.mount("/backoffice", host_app())
    return outer


#: A builtin without an inspectable signature (dict): called, returns a dict.
builtin_factory = dict


def wrapped_nested_app() -> FastAPI:
    """The admin's application mounted inside another one, behind middleware."""
    from starlette.middleware.gzip import GZipMiddleware  # noqa: PLC0415

    outer = FastAPI()
    outer.mount("/backoffice", GZipMiddleware(host_app()))
    return outer


def cyclic_app() -> FastAPI:
    """An application mounted into itself (pathological): the search must end."""
    app = host_app()
    app.mount("/loop", app)
    return app


def router_mounted_app() -> FastAPI:
    """The admin's application inside Mount(routes=[...]) (a bare Router)."""
    from starlette.routing import Mount  # noqa: PLC0415

    outer = FastAPI()
    outer.router.routes.append(Mount("/staff", routes=[Mount("/area", app=host_app())]))
    return outer


def _uploads(storage: Storage, audit_log: object = None) -> Admin:
    admin = Admin(
        FastAPI(),
        engine=create_async_engine(DATABASE_URL),
        auth_backend=DatabaseAuthBackend(AUTH),
        secret_key=SECRET,
        audit_log=audit_log or DatabaseAuditSink(AUDIT),  # type: ignore[arg-type]  # BrokenSink
        storage=storage,
    )
    admin.register(DocAdmin)
    return admin


def uploads() -> Admin:
    """Docs with two upload fields on a `LocalStorage` at `STORAGE_ROOT`."""
    return _uploads(LocalStorage(STORAGE_ROOT))


def uploads_quota() -> Admin:
    """As `uploads`, with an upload quota (its ledger is in `STORAGE_ROOT`)."""
    return _uploads(LocalStorage(STORAGE_ROOT, quota_bytes=10**6))


class _NoKeys:
    """A storage without the optional `keys()`."""

    async def save(self, key: str, chunks: AsyncIterator[bytes]) -> None:
        del key, chunks

    async def open(self, key: str) -> AsyncIterator[bytes]:
        raise FileNotFoundError(key)

    async def delete(self, key: str) -> None:
        del key


class _Down(_NoKeys):
    async def keys(self) -> AsyncIterator[tuple[str, datetime]]:
        nothing: tuple[tuple[str, datetime], ...] = ()
        for found in nothing:  # an async generator that fails on its first step
            yield found
        raise StorageUnavailable


class _CannotDelete(LocalStorage):
    async def delete(self, key: str) -> None:
        if key.endswith("stuck.txt"):
            raise PermissionError(key)
        await super().delete(key)


def uploads_without_keys() -> Admin:
    """A storage `pruneuploads` cannot list."""
    return _uploads(_NoKeys())


def uploads_down() -> Admin:
    """A storage that is unreachable while listing."""
    return _uploads(_Down())


def uploads_stuck() -> Admin:
    """A `LocalStorage` that cannot delete files named ``stuck.txt``."""
    return _uploads(_CannotDelete(STORAGE_ROOT))


class _BadKeys(LocalStorage):
    """Also lists an old name that is not a key: it must never be deleted."""

    async def keys(self) -> AsyncIterator[tuple[str, datetime]]:
        yield "../outside.txt", datetime(2000, 1, 1, tzinfo=UTC)
        async for found in super().keys():
            yield found

    async def delete(self, key: str) -> None:
        if key == "../outside.txt":
            raise AssertionError(key)
        await super().delete(key)


def uploads_bad_keys() -> Admin:
    """A storage listing a name that is not a key."""
    return _uploads(_BadKeys(STORAGE_ROOT))


def uploads_audit_broken() -> Admin:
    """Deletes files, then cannot record `cli:pruneuploads`."""
    return _uploads(LocalStorage(STORAGE_ROOT), BrokenSink())


class _CommitFailsSink:
    """Records into the CLI's transaction something its commit refuses."""

    async def record(self, session: AsyncSession, event: object) -> None:
        del event
        session.add(Doc(id=1))  # the test stores a doc with id 1 first


def uploads_commit_fails() -> Admin:
    """Deletes files, then the audit transaction fails to commit."""
    return _uploads(LocalStorage(STORAGE_ROOT), _CommitFailsSink())
