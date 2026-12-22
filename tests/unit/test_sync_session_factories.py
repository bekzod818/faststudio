"""Sync session factories and engines given to `Admin` (ADR-0027).

A sync `sessionmaker` becomes an `async_sessionmaker` over FastStudio's wrapper
engines; a host `async_sessionmaker` is used as it is.
"""

from __future__ import annotations

import copy
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from faststudio import Admin, ConfigurationError
from faststudio._sync_engine import coerce_sessionmaker, wrap_engine
from faststudio.contrib.sessions import DatabaseSessionStore, SessionModels
from tests._stubs import StubAuthBackend


class Base(DeclarativeBase):
    pass


class Note(Base):
    __tablename__ = "sync_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]


class OtherBase(DeclarativeBase):
    pass


class Tag(OtherBase):
    __tablename__ = "sync_tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str]


SESSIONS = SessionModels(Base)


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path}/factories.sqlite")
    Base.metadata.create_all(engine)
    yield engine
    wrap_engine(engine).sync_engine.dispose()  # stops the wrapper's idle workers
    engine.dispose()


@pytest.fixture
def other_host(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path}/other.sqlite")
    OtherBase.metadata.create_all(engine)
    yield engine
    wrap_engine(engine).sync_engine.dispose()  # stops the wrapper's idle workers
    engine.dispose()


class AuditedSession(Session):
    """A custom host Session class."""


async def test_a_sync_sessionmaker_becomes_an_async_one(host: Engine) -> None:
    flushes: list[str] = []
    maker = sessionmaker(
        host, class_=AuditedSession, autoflush=False, info={"app": "host"}, expire_on_commit=True
    )
    before = copy.copy(maker.kw)

    @event.listens_for(maker, "before_flush")
    def _on_maker(session: Session, *_: Any) -> None:
        flushes.append(f"maker:{type(session).__mro__[1].__name__}")

    @event.listens_for(AuditedSession, "before_flush")
    def _on_class(*_: Any) -> None:
        flushes.append("class")

    coerced = coerce_sessionmaker(maker)
    assert isinstance(coerced, async_sessionmaker)
    assert coerced.class_ is AsyncSession
    assert coerced.kw["sync_session_class"] is maker.class_
    assert coerced.kw["bind"] is wrap_engine(host)
    assert coerced.kw["autoflush"] is False
    assert coerced.kw["info"] == {"app": "host"}
    assert coerced.kw["expire_on_commit"] is False  # forced, for FastStudio's sessions only
    assert maker.kw == before  # the host's own factory is unchanged
    assert maker.kw["bind"] is host
    assert maker.kw["expire_on_commit"] is True
    async with coerced() as session:
        assert isinstance(session.sync_session, AuditedSession)
        session.add(Note(text="admin write"))
        await session.commit()
        assert session.sync_session.info == {"app": "host"}
    assert sorted(flushes) == ["class", "maker:AuditedSession"]  # host hooks ran on admin writes
    with maker() as own:  # the host keeps using its own factory
        assert own.scalar(select(Note.text)) == "admin write"


async def test_binds_are_wrapped_and_routed(host: Engine, other_host: Engine) -> None:
    maker = sessionmaker(binds={Base: host, OtherBase: other_host})
    coerced = coerce_sessionmaker(maker)
    assert coerced.kw["bind"] is None
    assert coerced.kw["binds"] == {Base: wrap_engine(host), OtherBase: wrap_engine(other_host)}
    assert maker.kw["binds"] == {Base: host, OtherBase: other_host}
    async with coerced() as session:
        session.add_all([Note(text="n"), Tag(label="t")])
        await session.commit()
    with Session(host) as notes, Session(other_host) as tags:
        assert notes.scalar(select(Note.text)) == "n"
        assert tags.scalar(select(Tag.label)) == "t"


def test_a_bind_and_binds_together(host: Engine, other_host: Engine) -> None:
    coerced = coerce_sessionmaker(sessionmaker(host, binds={OtherBase: other_host}))
    assert coerced.kw["bind"] is wrap_engine(host)
    assert coerced.kw["binds"] == {OtherBase: wrap_engine(other_host)}


class RoutingSession(Session):
    def get_bind(self, *args: Any, **kwargs: Any) -> Any:
        return super().get_bind(*args, **kwargs)


def test_refused_sessionmakers(host: Engine) -> None:
    async_engine = wrap_engine(host)
    with host.connect() as conn:
        cases: list[tuple[Any, str]] = [
            (sessionmaker(), "neither bind"),
            (sessionmaker(conn), "Connection"),
            (sessionmaker(binds={Base: conn}), "Connection"),
            (sessionmaker(binds={Base: host, OtherBase: async_engine}), "mixes"),
            (sessionmaker(binds={Base: async_engine}), "async_sessionmaker"),
            (sessionmaker(host, class_=RoutingSession), "get_bind"),
        ]
        for maker, match in cases:
            with pytest.raises(ConfigurationError, match=match):
                coerce_sessionmaker(maker)


# --------------------------------------------------------------------------- Admin


def _admin(**options: Any) -> Admin:
    return Admin(
        FastAPI(), auth_backend=StubAuthBackend(), secret_key=secrets.token_urlsafe(48), **options
    )


def test_admin_wraps_a_sync_engine(host: Engine) -> None:
    admin = _admin(engine=host)
    assert admin._session_maker.kw["bind"] is wrap_engine(host)
    assert admin._session_maker.kw["expire_on_commit"] is False
    assert admin._session_maker.class_ is AsyncSession


def test_admin_coerces_a_sync_sessionmaker(host: Engine) -> None:
    maker = sessionmaker(host)
    admin = _admin(session_maker=maker)
    assert admin._session_maker.kw["bind"] is wrap_engine(host)
    assert admin._session_maker.kw["sync_session_class"] is maker.class_


def test_admin_uses_a_host_async_sessionmaker_as_it_is(host: Engine) -> None:
    maker = async_sessionmaker(wrap_engine(host), expire_on_commit=True)
    admin = _admin(session_maker=maker)
    assert admin._session_maker is maker
    assert maker.kw["expire_on_commit"] is True  # never forced on the host's factory


def test_admin_explains_a_connection_given_as_engine(host: Engine) -> None:
    with host.connect() as conn, pytest.raises(ConfigurationError, match="pass the Engine"):
        _admin(engine=conn)


def test_admin_refuses_other_types(host: Engine) -> None:
    with pytest.raises(ConfigurationError, match="AsyncEngine or a sync Engine"):
        _admin(engine=object())
    with pytest.raises(ConfigurationError, match="async_sessionmaker or a sync sessionmaker"):
        _admin(session_maker=object())
    with pytest.raises(ConfigurationError, match="engine="):
        _admin(session_maker=sessionmaker(host, class_=RoutingSession))


async def test_the_session_store_shares_the_admins_wrapper(host: Engine) -> None:
    """A store over the admin's engine shares its wrapper, and so its cap (ADR-0027 §2)."""
    admin = _admin(engine=host)
    store = DatabaseSessionStore(SESSIONS, async_sessionmaker(wrap_engine(host)))
    assert store._maker.kw["bind"] is admin._session_maker.kw["bind"]
    await store.create(
        "a" * 64,
        session_id="sid",
        account_id="1",
        auth_version="v",
        created_at=1,
        expires_at=10**10,
        idle_timeout=None,
    )
    assert (await store.get("a" * 64)) is not None
