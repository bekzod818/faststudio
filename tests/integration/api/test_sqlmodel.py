"""SQLModel table models over the HTTP API (M61, docs/sqlmodel.md).

SQLModel table models are SQLAlchemy declarative models; these tests prove
list, search, filter, sort, create, edit, delete and relations work on them,
and pin what ``/meta`` publishes for the column types SQLModel generates (see
tests/factories/sqlmodel_models.py).

Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set;
with ``-p tests._sync_engines`` the same tests run on sync engines. The
lowest-dependencies CI job installs no SQLModel (it needs a newer Pydantic than
FastStudio's floor), so the module is skipped there.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

import httpx
import pytest

pytest.importorskip("sqlmodel")

from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlmodel.sql.sqltypes import UTCDateTime

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from faststudio.fields import FieldAdapter
from tests._databases import (
    MYSQL_URL,
    POSTGRES_URL,
    mysql_param,
    postgres_param,
    throwaway,
)
from tests.factories.models import AdminUser, Base
from tests.factories.sqlmodel_models import (
    TABLES,
    Rank,
    SmHero,
    SmHeroPower,
    SmPower,
    SmTeam,
)

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"
ADMIN_TABLES = [Base.metadata.tables["admin_users"]]
BORN = datetime(1990, 5, 17, 8, 30, tzinfo=UTC)


class HeroAdmin(ModelAdmin, model=SmHero):
    identity = "heroes"
    list_display = ("id", "name", "alias", "rank", "team_id", "born_at")
    search_fields = ("name", "alias")
    list_filter = ("rank",)
    ordering = ("id",)
    many_to_many = ("powers",)


class TeamAdmin(ModelAdmin, model=SmTeam):
    identity = "teams"
    search_fields = ("name",)
    related = ("heroes",)


class PowerAdmin(ModelAdmin, model=SmPower):
    identity = "powers"
    search_fields = ("name",)
    many_to_many = ("heroes",)


def _utc_to_python(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC)  # adapted datetimes arrive naive: read them as UTC


def _utc_to_wire(value: datetime) -> str:
    return value.astimezone(UTC).replace(tzinfo=None).isoformat()


#: The adapter docs/sqlmodel.md recommends for SQLModel's ``datetime`` columns.
UTC_DATETIME = FieldAdapter(
    match=UTCDateTime,
    field_type="datetime",
    to_python=_utc_to_python,
    to_wire=_utc_to_wire,
    supports=frozenset({"order"}),
)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/sqlmodel.db")

        @event.listens_for(engine.sync_engine, "connect")
        def _foreign_keys(dbapi_connection: Any, _record: Any) -> None:
            dbapi_connection.execute("PRAGMA foreign_keys=ON")

    tables = [*ADMIN_TABLES, *TABLES]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=ADMIN_TABLES)
        await conn.run_sync(TABLES[0].metadata.drop_all, tables=list(TABLES))
        for table in tables:
            await conn.run_sync(table.create)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        # No explicit keys: the database numbers the rows 1, 2, 3 in insert order
        # (explicit keys would leave PostgreSQL's sequence behind).
        core = SmTeam(name="Core", headquarters="Tashkent")
        ops = SmTeam(name="Ops", headquarters="Samarkand")
        flight, strength, speed = (
            SmPower(name="flight"),
            SmPower(name="strength"),
            SmPower(name="speed"),
        )
        session.add_all([core, ops, flight, strength, speed])
        await session.flush()
        for hero in (
            SmHero(
                name="Ann",
                alias="Spark",
                age=30,
                rank=Rank.VETERAN,
                team_id=core.id,
                profile={"city": "Tashkent"},
                skills=["lasso"],
                born_at=BORN,
            ),
            SmHero(name="Bob", born_at=datetime(1980, 1, 1, tzinfo=UTC)),
            SmHero(
                name="Cid",
                alias="Shadow",
                rank=Rank.LEGEND,
                team_id=ops.id,
                born_at=datetime(1995, 1, 1, tzinfo=UTC),
            ),
        ):
            session.add(hero)
            await session.flush()
        session.add_all(SmHeroPower(hero_id=1, power_id=p.id) for p in (flight, speed))
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(TABLES[0].metadata.drop_all, tables=list(TABLES))
            await conn.run_sync(Base.metadata.drop_all, tables=ADMIN_TABLES)
        await engine.dispose()


@pytest.fixture
def admin_options() -> dict[str, Any]:
    return {}


@pytest.fixture
def hero_admin() -> type[ModelAdmin]:
    """The `SmHero` admin; tests override it with `parametrize`."""
    return HeroAdmin


@pytest.fixture
def admin(
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    admin_options: dict[str, Any],
    hero_admin: type[ModelAdmin],
) -> Admin:
    instance = Admin(
        app,
        engine=db,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        **admin_options,
    )
    for model_admin in (hero_admin, TeamAdmin, PowerAdmin):
        instance.register(model_admin)
    return instance


@pytest.fixture
async def api(app: FastAPI, admin: Admin) -> AsyncIterator[httpx.AsyncClient]:
    del admin
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        await http.get(f"{API}/auth/me")
        response = await http.post(
            f"{API}/auth/login",
            json={"username": "admin", "password": PASSWORD},
            headers=_headers(http),
        )
        assert response.status_code == 200, response.text
        yield http


def _headers(http: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _fields(api: httpx.AsyncClient, identity: str) -> dict[str, dict[str, Any]]:
    response = await api.get(f"{API}/meta")
    assert response.status_code == 200, response.text
    model = next(m for m in response.json()["models"] if m["identity"] == identity)
    return {f["name"]: f for f in model["fields"]}


async def _list(api: httpx.AsyncClient, identity: str = "heroes", **params: Any) -> list[str]:
    response = await api.get(f"{API}/models/{identity}/items", params=params)
    assert response.status_code == 200, response.text
    return [row["data"]["name"] for row in response.json()["items"]]


async def _hero(db: AsyncEngine, pk: int) -> SmHero | None:
    async with AsyncSession(db) as session:
        return await session.get(SmHero, pk)


async def _power_ids(db: AsyncEngine, hero_id: int) -> list[int]:
    link = TABLES[-1]  # sm_hero_powers
    async with AsyncSession(db) as session:
        rows = await session.scalars(
            select(link.c.power_id).where(link.c.hero_id == hero_id).order_by(link.c.power_id)
        )
        return list(rows)


# --------------------------------------------------------------------------- metadata


def _flags(field: dict[str, Any]) -> tuple[Any, ...]:
    return (
        field["type"],
        field["required"],
        field["nullable"],
        field["readonly"],
        field["max_length"],
        field["has_default"],
    )


#: (type, required, nullable, readonly, max_length, has_default) per hero field.
HERO_FIELDS = {
    "id": ("integer", False, False, True, None, False),  # `int | None` key: database-numbered
    "name": ("string", True, False, False, 50, False),  # AutoString(length=50)
    "alias": ("string", False, True, False, 50, False),  # default=None: no column default
    "age": ("integer", False, True, False, None, False),
    "rank": ("enum", False, False, False, None, True),
    "ref": ("uuid", False, False, False, None, True),  # default_factory
    "joined_at": ("datetime", False, False, False, None, True),  # NaiveDatetime
    "seen_at": ("datetime", False, True, False, None, False),  # sa_type=DateTime(timezone=True)
    "born_at": ("unsupported", False, True, True, None, False),  # UTCDateTime, see the adapter
    "profile": ("json", False, True, False, None, False),  # sa_column=Column(JSON)
    "skills": ("json", False, False, False, None, True),  # sa_type=JSON
    "notes": ("text", False, True, False, None, False),
    "motto": ("string", False, False, False, 255, True),  # AutoString(): 255, as on MySQL
    "team_id": ("foreign_key", False, True, False, None, False),
    "powers": ("many_to_many", False, False, False, None, True),  # no keys by default
}


async def test_meta_describes_every_sqlmodel_column(api: httpx.AsyncClient) -> None:
    fields = await _fields(api, "heroes")
    assert {name: _flags(field) for name, field in fields.items()} == HERO_FIELDS
    assert [c["value"] for c in fields["rank"]["choices"]] == ["ROOKIE", "VETERAN", "LEGEND"]
    assert fields["rank"]["default"] == "ROOKIE"
    assert fields["motto"]["default"] == "Never give up"
    assert fields["ref"]["default"] is None  # a factory: applied on insert, never published
    assert (fields["joined_at"]["timezone"], fields["seen_at"]["timezone"]) == (False, True)
    assert fields["id"]["primary_key"]
    assert fields["team_id"]["relation"]["target_identity"] == "teams"
    assert fields["powers"]["relation"]["target_identity"] == "powers"


async def test_help_text_comes_from_the_column_comment(api: httpx.AsyncClient) -> None:
    fields = await _fields(api, "heroes")
    assert fields["notes"]["help_text"] == "Free-form notes"  # sa_column=Column(..., comment=)
    assert fields["motto"]["help_text"] == "Shown on the hero card"  # sa_column_kwargs
    # Field(description=...) is Pydantic metadata SQLModel never puts on the column.
    assert "The hero's motto" not in (await api.get(f"{API}/meta")).text


class DescribedHeroAdmin(HeroAdmin, model=SmHero):
    """The docs/sqlmodel.md recipe: help text from ``Field(description=...)``, opted in."""

    help_texts = MappingProxyType(
        {n: f.description for n, f in SmHero.model_fields.items() if f.description}
    )


@pytest.mark.parametrize("hero_admin", [DescribedHeroAdmin])
async def test_help_texts_can_publish_field_descriptions(api: httpx.AsyncClient) -> None:
    fields = await _fields(api, "heroes")
    assert fields["motto"]["help_text"] == "The hero's motto"  # beats the column comment
    assert fields["notes"]["help_text"] == "Free-form notes"  # no description: the comment
    assert fields["name"]["help_text"] is None


async def test_a_string_without_max_length_gets_the_smallest_stored_length(
    api: httpx.AsyncClient,
) -> None:
    """``str`` is VARCHAR(255) on MySQL and MariaDB: FastStudio publishes 255 everywhere."""
    fields = await _fields(api, "teams")
    assert _flags(fields["headquarters"]) == ("string", True, False, False, 255, False)
    assert _flags(fields["name"]) == ("string", True, False, False, 40, False)


@pytest.mark.parametrize("admin_options", [{"field_adapters": [UTC_DATETIME]}])
async def test_an_adapter_makes_sqlmodel_datetimes_editable(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    born = (await _fields(api, "heroes"))["born_at"]
    assert _flags(born) == ("datetime", False, True, False, None, False)
    response = await api.get(f"{API}/models/heroes/items/1")
    assert response.json()["data"]["born_at"] == "1990-05-17T08:30:00"
    response = await api.patch(
        f"{API}/models/heroes/items/1",
        json={"born_at": "2001-02-03T04:05:06"},
        headers=_headers(api),
    )
    assert response.status_code == 200, response.text
    hero = await _hero(db, 1)
    assert hero is not None
    assert hero.born_at == datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)
    newest = await _list(api, ordering="-born_at", page_size=1)
    assert newest == ["Ann"]


# --------------------------------------------------------------------------- list


async def test_list_search_filter_and_sort(api: httpx.AsyncClient) -> None:
    assert await _list(api) == ["Ann", "Bob", "Cid"]
    assert await _list(api, ordering="-name") == ["Cid", "Bob", "Ann"]
    assert await _list(api, ordering="alias") in (
        ["Bob", "Cid", "Ann"],  # NULL first (SQLite, MySQL)
        ["Cid", "Ann", "Bob"],  # NULL last (PostgreSQL)
    )
    assert await _list(api, q="spa") == ["Ann"]  # the nullable alias
    assert await _list(api, q="ci") == ["Cid"]
    assert await _list(api, **{"filter[rank]": "LEGEND"}) == ["Cid"]
    assert await _list(api, **{"filter[rank]": "ROOKIE"}) == ["Bob"]
    assert await _list(api, "teams", q="cor") == ["Core"]


async def test_list_and_retrieve_render_every_type(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/models/heroes/items/1")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["name"], data["alias"], data["age"], data["rank"]) == (
        "Ann",
        "Spark",
        30,
        "VETERAN",
    )
    uuid.UUID(data["ref"])
    datetime.fromisoformat(data["joined_at"])
    assert (data["profile"], data["skills"]) == ({"city": "Tashkent"}, ["lasso"])
    assert data["team_id"] == 1
    assert sorted(data["powers"]) == [1, 3]
    assert response.json()["labels"]["team_id"] == "Core"


# --------------------------------------------------------------------------- relations


async def test_relation_choices_and_related_panel(api: httpx.AsyncClient) -> None:
    teams = (await api.get(f"{API}/models/heroes/fields/team_id/choices")).json()
    assert [item["label"] for item in teams["items"]] == ["Core", "Ops"]
    powers = (await api.get(f"{API}/models/heroes/fields/powers/choices")).json()
    assert sorted(item["label"] for item in powers["items"]) == ["flight", "speed", "strength"]
    panel = {"related_to": "teams.heroes", "parent": "1"}
    assert await _list(api, **panel) == ["Ann"]
    response = await api.get(f"{API}/models/powers/items/1")
    assert response.json()["data"]["heroes"] == [1]  # the other side of the link model


# --------------------------------------------------------------------------- writes


async def test_create_with_relations_and_defaults(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    response = await api.post(
        f"{API}/models/heroes/items",
        json={
            "name": "Dee",
            "rank": "LEGEND",
            "team_id": 2,
            "powers": [2, 3],
            "seen_at": "2026-01-02T03:04:05+05:00",
            "profile": {"tier": 1},
            "skills": ["a", "b"],
        },
        headers=_headers(api),
    )
    assert response.status_code == 201, response.text
    pk = int(response.json()["pk"])
    hero = await _hero(db, pk)
    assert hero is not None
    assert (hero.name, hero.rank, hero.team_id) == ("Dee", Rank.LEGEND, 2)
    assert isinstance(hero.ref, uuid.UUID)  # default_factory
    assert isinstance(hero.joined_at, datetime)
    assert hero.seen_at is not None
    # A naive value from SQLite or MySQL is UTC (docs/configuration.md); strict on the instant.
    seen = hero.seen_at if hero.seen_at.tzinfo else hero.seen_at.replace(tzinfo=UTC)
    assert seen == datetime(2026, 1, 1, 22, 4, 5, tzinfo=UTC)
    assert (hero.profile, hero.skills, hero.motto) == ({"tier": 1}, ["a", "b"], "Never give up")
    assert await _power_ids(db, pk) == [2, 3]


async def test_create_with_only_required_fields(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    response = await api.post(
        f"{API}/models/heroes/items", json={"name": "Eve"}, headers=_headers(api)
    )
    assert response.status_code == 201, response.text
    hero = await _hero(db, int(response.json()["pk"]))
    assert hero is not None
    assert (hero.alias, hero.age, hero.rank, hero.team_id) == (None, None, Rank.ROOKIE, None)
    assert (hero.profile, hero.skills) == ({}, [])  # default_factory, also on sa_column


@pytest.mark.parametrize(
    ("body", "loc"),
    [
        ({}, ["name"]),
        ({"name": "x" * 51}, ["name"]),
        ({"name": "Fay", "rank": "SIDEKICK"}, ["rank"]),
        ({"name": "Fay", "ref": "not-a-uuid"}, ["ref"]),
        ({"name": "Fay", "id": 99}, ["id"]),  # database-numbered key
        ({"name": "Fay", "born_at": "2026-01-01T00:00:00"}, ["born_at"]),  # unsupported
    ],
)
async def test_invalid_writes_are_refused(
    api: httpx.AsyncClient, body: dict[str, Any], loc: list[str]
) -> None:
    response = await api.post(f"{API}/models/heroes/items", json=body, headers=_headers(api))
    assert response.status_code == 422, response.text
    assert loc in [issue["loc"] for issue in response.json()["error"]["details"]]


async def test_edit_fields_and_relations(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    response = await api.patch(
        f"{API}/models/heroes/items/1",
        json={"alias": None, "rank": "ROOKIE", "team_id": None, "powers": [2], "age": 31},
        headers=_headers(api),
    )
    assert response.status_code == 200, response.text
    hero = await _hero(db, 1)
    assert hero is not None
    assert (hero.alias, hero.rank, hero.team_id, hero.age) == (None, Rank.ROOKIE, None, 31)
    assert await _power_ids(db, 1) == [2]
    assert hero.born_at == BORN  # untouched: SQLModel's UTCDateTime round-trips


async def test_delete(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    response = await api.delete(f"{API}/models/heroes/items/2", headers=_headers(api))
    assert response.status_code == 204, response.text
    assert await _hero(db, 2) is None
    assert await _list(api) == ["Ann", "Cid"]


async def test_a_string_without_max_length_is_refused_over_255_everywhere(
    api: httpx.AsyncClient,
) -> None:
    """Never silently truncated by a non-strict MySQL: FastStudio refuses it first."""
    body = {"name": "Long", "headquarters": "h" * 256}
    response = await api.post(f"{API}/models/teams/items", json=body, headers=_headers(api))
    assert response.status_code == 422, response.text
    assert [issue["loc"] for issue in response.json()["error"]["details"]] == [["headquarters"]]
    body["headquarters"] = "h" * 255
    response = await api.post(f"{API}/models/teams/items", json=body, headers=_headers(api))
    assert response.status_code == 201, response.text
