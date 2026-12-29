"""Foreign keys of Enum and Boolean type over HTTP (#172).

The model registers without `readonly_fields`; `/meta`, lists, the `choice`
filter, create and update work, and writes are validated against the enum.
The target's row scope applies to new values (ADR-0014, threat model T5),
and `readonly_fields` / `exclude` still refuse the field in writes.

Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set
(tests/_databases.py).
"""

from __future__ import annotations

import enum
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import (
    Boolean,
    ColumnElement,
    Enum,
    ForeignKey,
    Integer,
    String,
    cast,
    event,
    select,
)
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1"
CSRF = "x-faststudio-csrf"


class _Base(DeclarativeBase):
    pass


class Medal(enum.Enum):
    GOLD = "gold"
    SILVER = "silver"
    BRONZE = "bronze"
    #: Its podium exists but is outside the podium admin's row scope.
    IRON = "iron"


def _member_values(enum_class: type[enum.Enum]) -> list[str]:
    return [str(member.value) for member in enum_class]


#: Stores the member's value (`"gold"`), not its name.
_BY_VALUE = Enum(Medal, name="e_medal_value", values_callable=_member_values)


class Podium(_Base):
    __tablename__ = "e_podiums"

    medal: Mapped[Medal] = mapped_column(Enum(Medal, name="e_medal"), primary_key=True)
    title: Mapped[str] = mapped_column(String(20))


class Lamp(_Base):
    __tablename__ = "e_lamps"

    on: Mapped[bool] = mapped_column(Boolean, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(20))


class Award(_Base):
    __tablename__ = "e_awards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    medal: Mapped[Medal] = mapped_column(Enum(Medal, name="e_medal"), ForeignKey("e_podiums.medal"))
    spare: Mapped[Medal | None] = mapped_column(ForeignKey("e_podiums.medal"))
    lamp: Mapped[bool | None] = mapped_column(ForeignKey("e_lamps.on"))


class Stripe(_Base):
    __tablename__ = "e_stripes"

    medal: Mapped[Medal] = mapped_column(_BY_VALUE, primary_key=True)


class Ribbon(_Base):
    __tablename__ = "e_ribbons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    stripe: Mapped[Medal] = mapped_column(_BY_VALUE, ForeignKey("e_stripes.medal"))


class PodiumAdmin(ModelAdmin, model=Podium):
    identity = "podiums"
    list_display = ("medal", "title")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return Podium.medal != Medal.IRON


class StripeAdmin(ModelAdmin, model=Stripe):
    identity = "stripes"


class RibbonAdmin(ModelAdmin, model=Ribbon):
    identity = "ribbons"


class LampAdmin(ModelAdmin, model=Lamp):
    identity = "lamps"
    list_display = ("on", "title")


class AwardAdmin(ModelAdmin, model=Award):
    identity = "awards"
    list_display = ("id", "medal", "spare", "lamp")
    list_filter = ("medal", "spare", "lamp")
    ordering = ("id",)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/enum_fk.db")

        @event.listens_for(engine.sync_engine, "connect")
        def _enforce_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
            dbapi_connection.execute("PRAGMA foreign_keys=ON")

    tables = [Base.metadata.tables["admin_users"]]
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await conn.run_sync(_Base.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password("pw-admin"), is_admin=True)
        )
        session.add_all(
            [
                Podium(medal=Medal.GOLD, title="First"),
                Podium(medal=Medal.SILVER, title="Second"),
                Podium(medal=Medal.IRON, title="Hidden"),
            ]
        )
        session.add_all([Lamp(on=True, title="Lit"), Stripe(medal=Medal.GOLD)])
        await session.flush()
        session.add_all(
            [
                Award(id=1, medal=Medal.GOLD, spare=None, lamp=True),
                Award(id=2, medal=Medal.SILVER, spare=Medal.GOLD, lamp=None),
                Award(id=9, medal=Medal.IRON, spare=None, lamp=True),  # stored before scoping
            ]
        )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(_Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await engine.dispose()


@asynccontextmanager
async def _signed_in(
    app: FastAPI, db: AsyncEngine, secret_key: str, admins: Sequence[type[ModelAdmin]]
) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    for admin_class in admins:
        admin.register(admin_class)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        await client.get(f"{API}/auth/me")
        response = await client.post(
            f"{API}/auth/login",
            json={"username": "admin", "password": "pw-admin"},
            headers={CSRF: client.cookies["faststudio_csrftoken"]},
        )
        assert response.status_code == 200
        yield client


#: Opens a signed-in client on an admin with these `ModelAdmin` classes.
Connect = Callable[[Sequence[type[ModelAdmin]]], AbstractAsyncContextManager[httpx.AsyncClient]]


@pytest.fixture
def connect(
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Connect:
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    return lambda admins: _signed_in(app, db, secret_key, admins)


@pytest.fixture
async def api(connect: Connect) -> AsyncIterator[httpx.AsyncClient]:
    async with connect((PodiumAdmin, LampAdmin, AwardAdmin, StripeAdmin, RibbonAdmin)) as client:
        yield client


def _headers(api: httpx.AsyncClient) -> dict[str, str]:
    return {CSRF: api.cookies["faststudio_csrftoken"]}


async def _stored(db: AsyncEngine, pk: int) -> tuple[Medal, Medal | None, bool | None] | None:
    async with AsyncSession(db) as session:
        award = await session.get(Award, pk)
        return None if award is None else (award.medal, award.spare, award.lamp)


def _issue_locs(response: httpx.Response) -> list[list[Any]]:
    body = response.json()
    assert body["error"]["code"] == "validation_error", body
    return [issue["loc"] for issue in body["error"]["details"]]


async def test_meta_describes_the_foreign_keys(api: httpx.AsyncClient) -> None:
    meta = (await api.get(f"{API}/meta")).json()
    awards = next(m for m in meta["models"] if m["identity"] == "awards")
    fields = {f["name"]: f for f in awards["fields"]}
    for name, value_type, target in (
        ("medal", "enum", "podiums"),
        ("spare", "enum", "podiums"),
        ("lamp", "boolean", "lamps"),
    ):
        field = fields[name]
        assert field["type"] == "foreign_key"
        assert field["readonly"] is False
        assert field["choices"] is None
        assert field["relation"] == {
            "target_identity": target,
            "target_field": "medal" if target == "podiums" else "on",
            "value_type": value_type,
        }
    assert fields["medal"]["required"] is True
    assert awards["list_filter"] == [
        {"field": "medal", "kind": "choice", "choices": []},
        {"field": "spare", "kind": "choice", "choices": []},
        {"field": "lamp", "kind": "choice", "choices": []},
    ]


async def test_list_and_retrieve_send_member_names(api: httpx.AsyncClient) -> None:
    listed = await api.get(f"{API}/models/awards/items")
    assert listed.status_code == 200, listed.text
    rows = listed.json()["items"]
    assert [row["data"] for row in rows] == [
        {"id": 1, "medal": "GOLD", "spare": None, "lamp": True},
        {"id": 2, "medal": "SILVER", "spare": "GOLD", "lamp": None},
        {"id": 9, "medal": "IRON", "spare": None, "lamp": True},
    ]
    one = await api.get(f"{API}/models/awards/items/2")
    assert one.status_code == 200, one.text
    assert one.json()["data"]["spare"] == "GOLD"


async def test_the_choice_filter_takes_null(api: httpx.AsyncClient) -> None:
    for field, expected in (("spare", ["1", "9"]), ("lamp", ["2"])):
        response = await api.get(f"{API}/models/awards/items", params={f"filter[{field}]": "null"})
        assert response.status_code == 200, response.text
        assert [row["pk"] for row in response.json()["items"]] == expected


async def test_create_with_enum_foreign_keys(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    body = {"id": 3, "medal": "SILVER", "spare": "GOLD", "lamp": True}
    response = await api.post(f"{API}/models/awards/items", json=body, headers=_headers(api))
    assert response.status_code == 201, response.text
    assert response.json()["data"] == body
    assert await _stored(db, 3) == (Medal.SILVER, Medal.GOLD, True)


@pytest.mark.parametrize(
    ("body", "loc"),
    [
        ({"id": 3, "medal": "silver"}, ["medal"]),  # the value, not the name
        ({"id": 3, "medal": "Medal.SILVER"}, ["medal"]),
        ({"id": 3, "medal": "PLATINUM"}, ["medal"]),
        ({"id": 3, "medal": None}, ["medal"]),
        ({"id": 3, "medal": 1}, ["medal"]),
        ({"id": 3}, ["medal"]),  # required
        ({"id": 3, "medal": "GOLD", "spare": "PLATINUM"}, ["spare"]),
        ({"id": 3, "medal": "GOLD", "lamp": "yes"}, ["lamp"]),
    ],
)
async def test_create_refuses_values_the_column_cannot_hold(
    api: httpx.AsyncClient, db: AsyncEngine, body: dict[str, Any], loc: list[Any]
) -> None:
    response = await api.post(f"{API}/models/awards/items", json=body, headers=_headers(api))
    assert response.status_code == 422, response.text
    assert loc in _issue_locs(response)
    assert await _stored(db, 3) is None


async def test_update_with_enum_foreign_keys(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    response = await api.patch(
        f"{API}/models/awards/items/1",
        json={"medal": "SILVER", "spare": "SILVER", "lamp": None},
        headers=_headers(api),
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"id": 1, "medal": "SILVER", "spare": "SILVER", "lamp": None}
    assert await _stored(db, 1) == (Medal.SILVER, Medal.SILVER, None)


@pytest.mark.parametrize(
    ("body", "loc"),
    [
        ({"medal": "gold"}, ["medal"]),
        ({"medal": "PLATINUM"}, ["medal"]),
        ({"medal": None}, ["medal"]),
        ({"spare": ""}, ["spare"]),
    ],
)
async def test_update_refuses_values_the_column_cannot_hold(
    api: httpx.AsyncClient, db: AsyncEngine, body: dict[str, Any], loc: list[Any]
) -> None:
    response = await api.patch(f"{API}/models/awards/items/1", json=body, headers=_headers(api))
    assert response.status_code == 422, response.text
    assert loc in _issue_locs(response)
    assert await _stored(db, 1) == (Medal.GOLD, None, True)


async def test_a_member_without_a_target_row_is_refused(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """`BRONZE` is a valid enum member, but no podium has it (foreign keys enforced)."""
    response = await api.patch(
        f"{API}/models/awards/items/1", json={"medal": "BRONZE"}, headers=_headers(api)
    )
    assert response.status_code == 422, response.text
    assert ["medal"] in _issue_locs(response)
    assert await _stored(db, 1) == (Medal.GOLD, None, True)


# --------------------------------------------------------------------------- row scope


async def test_a_member_outside_the_target_scope_is_refused_like_a_missing_one(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """`IRON`'s podium exists but is hidden by `visible_rows` (ADR-0014)."""
    url = f"{API}/models/awards/items/1"
    hidden = await api.patch(url, json={"medal": "IRON"}, headers=_headers(api))
    missing = await api.patch(url, json={"medal": "BRONZE"}, headers=_headers(api))
    assert hidden.status_code == 422, hidden.text
    assert hidden.json() == missing.json()
    assert hidden.json()["error"]["details"][0]["type"] == "foreign_key"
    created = await api.post(
        f"{API}/models/awards/items", json={"id": 3, "medal": "IRON"}, headers=_headers(api)
    )
    assert created.status_code == 422, created.text
    assert created.json()["error"]["details"][0]["type"] == "foreign_key"
    assert await _stored(db, 1) == (Medal.GOLD, None, True)
    assert await _stored(db, 3) is None


async def test_the_stored_out_of_scope_member_may_be_sent_back(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """Sending back the stored value never fails because its target left the scope."""
    response = await api.patch(
        f"{API}/models/awards/items/9",
        json={"medal": "IRON", "spare": "GOLD"},
        headers=_headers(api),
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["medal"] == "IRON"
    assert await _stored(db, 9) == (Medal.IRON, Medal.GOLD, True)


# --------------------------------------------------------------------------- readonly / exclude


@pytest.mark.parametrize("option", ["readonly_fields", "exclude"])
@pytest.mark.parametrize("field", ["medal", "spare"])
async def test_a_readonly_or_excluded_enum_foreign_key_is_refused_in_writes(
    connect: Connect, db: AsyncEngine, option: str, field: str
) -> None:
    restricted = type(
        "RestrictedAwardAdmin",
        (ModelAdmin,),
        {"identity": "awards", option: (field,)},
        model=Award,
    )
    async with connect((PodiumAdmin, restricted)) as api:
        patched = await api.patch(
            f"{API}/models/awards/items/1", json={field: "SILVER"}, headers=_headers(api)
        )
        assert patched.status_code == 422, patched.text
        assert [field] in _issue_locs(patched)
        created = await api.post(
            f"{API}/models/awards/items",
            json={"id": 3, "medal": "GOLD", "spare": "SILVER", field: "SILVER"},
            headers=_headers(api),
        )
        assert created.status_code == 422, created.text
        assert [field] in _issue_locs(created)
    assert await _stored(db, 1) == (Medal.GOLD, None, True)
    assert await _stored(db, 3) is None


# --------------------------------------------------------------------------- values_callable


async def test_an_enum_foreign_key_stored_by_value_is_written_by_name(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """With `values_callable` the column stores `"gold"`; the wire still uses `GOLD`."""
    response = await api.post(
        f"{API}/models/ribbons/items", json={"id": 1, "stripe": "GOLD"}, headers=_headers(api)
    )
    assert response.status_code == 201, response.text
    assert response.json()["data"] == {"id": 1, "stripe": "GOLD"}
    column = Ribbon.__table__.c.stripe
    async with AsyncSession(db) as session:
        raw = (await session.execute(select(cast(column, String(10))))).scalar_one()
    assert raw == "gold"
    one = await api.get(f"{API}/models/ribbons/items/1")
    assert one.json()["data"]["stripe"] == "GOLD"
    refused = await api.post(
        f"{API}/models/ribbons/items", json={"id": 2, "stripe": "gold"}, headers=_headers(api)
    )
    assert refused.status_code == 422, refused.text
    assert ["stripe"] in _issue_locs(refused)
