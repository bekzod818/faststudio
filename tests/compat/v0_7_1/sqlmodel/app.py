"""The example application: SQLModel table models on an async engine.

    export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    python -m examples.sqlmodel   # first start creates the tables and demo data; Ctrl-C
    faststudio createadmin --app tests.compat.v0_7_1.sqlmodel.app:create_app --username admin
    python -m examples.sqlmodel   # http://127.0.0.1:8000/admin

The database defaults to ``./sqlmodel-example.db``
(``FASTSTUDIO_EXAMPLE_DATABASE_URL`` overrides it). Tables are created at
startup to keep the example short; a real application uses its migrations.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy import Connection, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlmodel import col
from sqlmodel.sql.sqltypes import UTCDateTime

from tests.compat.v0_7_1.sqlmodel.models import TABLES, Hero, Power, Rank, Team, User
from faststudio import Admin, ModelAdmin, ModelUserBackend
from faststudio.auth.passwords import hash_password_async
from faststudio.fields import FieldAdapter

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./sqlmodel-example.db"


def _utc_from_wire(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC)  # the admin sends naive UTC values


def _utc_to_wire(value: datetime) -> str:
    return value.astimezone(UTC).replace(tzinfo=None).isoformat()


#: SQLModel stores `datetime` fields as its own UTCDateTime type, which converts
#: values, so FastStudio shows it read-only until an adapter maps it
#: (docs/sqlmodel.md). The values are UTC.
UTC_DATETIME = FieldAdapter(
    match=UTCDateTime,
    field_type="datetime",
    to_python=_utc_from_wire,
    to_wire=_utc_to_wire,
    supports=frozenset({"order"}),
)


class HeroAdmin(ModelAdmin, model=Hero):
    identity = "heroes"
    list_display = ("id", "name", "rank", "team_id", "created_at")
    search_fields = ("name", "real_name")
    list_filter = ("rank",)
    ordering = ("name",)
    many_to_many = ("powers",)


class TeamAdmin(ModelAdmin, model=Team):
    identity = "teams"
    list_display = ("id", "name", "headquarters")
    search_fields = ("name", "headquarters")
    #: A panel listing the team's heroes on its page (ADR-0021).
    related = ("heroes",)


class PowerAdmin(ModelAdmin, model=Power):
    identity = "powers"
    list_display = ("id", "name")
    search_fields = ("name",)
    many_to_many = ("heroes",)


def _create(connection: Connection) -> None:
    for table in TABLES:
        table.create(connection, checkfirst=True)


async def _create_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(_create)


async def _seed(engine: AsyncEngine) -> None:
    async with AsyncSession(engine) as session, session.begin():
        if await session.scalar(select(func.count()).select_from(Team)):
            return
        preventers = Team(name="Preventers", headquarters="Sharp Tower")
        z_force = Team(name="Z-Force", headquarters="Sister Margaret's Bar")
        flight, strength, speed = Power(name="flight"), Power(name="strength"), Power(name="speed")
        session.add_all(
            [
                Hero(
                    name="Deadpond",
                    real_name="Dive Wilson",
                    rank=Rank.LEGEND,
                    team=z_force,
                    powers=[strength],
                    first_seen=date(2016, 2, 12),
                    profile={"catchphrase": "Maximum effort"},
                ),
                Hero(
                    name="Rusty-Man",
                    real_name="Tommy Sharp",
                    age=48,
                    rank=Rank.VETERAN,
                    team=preventers,
                    powers=[flight, strength],
                ),
                Hero(name="Spider-Boy", real_name="Pedro Parqueador", powers=[speed]),
            ]
        )


async def _create_admin(engine: AsyncEngine, username: str, password: str) -> None:
    """Create (or reset) an admin; for throwaway demo and test databases only."""
    password_hash = await hash_password_async(password)
    async with AsyncSession(engine) as session, session.begin():
        user = await session.scalar(select(User).where(col(User.username) == username))
        if user is None:
            user = User(username=username, password_hash=password_hash)
            session.add(user)
        user.password_hash = password_hash
        user.is_active = True
        user.is_admin = True


def create_app(
    database_url: str | None = None,
    *,
    bootstrap_admin: tuple[str, str] | None = None,
) -> FastAPI:
    """Build the example app.

    ``bootstrap_admin`` (username, password) creates or resets that admin at
    startup; it exists for throwaway databases (see ``__main__``). Real
    deployments use ``faststudio createadmin``.
    """
    engine = create_async_engine(
        database_url or os.environ.get("FASTSTUDIO_EXAMPLE_DATABASE_URL", DEFAULT_DATABASE_URL),
        hide_parameters=True,  # keep bound values (password hashes) out of logs
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            await _create_tables(engine)
            await _seed(engine)
            if bootstrap_admin is not None:
                await _create_admin(engine, *bootstrap_admin)
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="FastStudio SQLModel example", lifespan=lifespan)

    @app.get("/", include_in_schema=False)
    async def home() -> RedirectResponse:
        return RedirectResponse("/admin/")

    # engine=, not a sessionmaker of SQLModel's AsyncSession: FastStudio's own
    # sessions are SQLAlchemy's AsyncSession (docs/sqlmodel.md, "Sessions").
    # secret_key comes from FASTSTUDIO_SECRET_KEY.
    admin = Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(User),
        field_adapters=[UTC_DATETIME],
    )
    for model_admin in (HeroAdmin, TeamAdmin, PowerAdmin):
        admin.register(model_admin)
    return app
