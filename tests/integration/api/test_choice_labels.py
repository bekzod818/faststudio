"""`ModelAdmin.choice_labels` over HTTP (ADR-0033, #143).

`/meta` field and filter choices and dashboard chart points carry the label
in the request locale; wire values (filters, writes, list data, exports)
keep the member names.
"""

from __future__ import annotations

import enum
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Enum, Integer, String, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from faststudio._i18n import Text
from faststudio.dashboard import Chart
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1"
CSRF = "x-faststudio-csrf"
LOCALES = ("en", "uz", "ru")


class _Base(DeclarativeBase):
    pass


class Stage(enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class Post(_Base):
    __tablename__ = "cl_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(40))
    stage: Mapped[Stage | None] = mapped_column(Enum(Stage, name="cl_stage"))
    #: A string `sqlalchemy.Enum`: its choices are the strings themselves.
    tone: Mapped[str] = mapped_column(Enum("calm", "loud", name="cl_tone"), default="calm")


class PostAdmin(ModelAdmin, model=Post):
    identity = "posts"
    list_display = ("id", "title", "stage", "tone")
    list_filter = ("stage", "tone")
    ordering = ("id",)
    can_export = True
    export_fields = ("id", "stage", "tone")
    choice_labels = {  # noqa: RUF012 - as docs/configuration.md writes options
        "stage": {
            Stage.PUBLISHED: {"en": "Live", "uz": "Nashr qilingan", "ru": "Опубликован"},
            "DRAFT": {"en": "Draft", "ru": "Черновик"},  # no uz: the en text
            # ARCHIVED is left out: the humanized name in every locale.
        },
        "tone": {"loud": {"en": "Loud", "uz": "Baland", "ru": "Громко"}},
    }


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/choice_labels.db")
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=[Base.metadata.tables["admin_users"]])
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password("pw-admin"), is_admin=True)
        )
        session.add_all(
            [
                Post(id=1, title="one", stage=Stage.PUBLISHED, tone="loud"),
                Post(id=2, title="two", stage=Stage.PUBLISHED, tone="calm"),
                Post(id=3, title="three", stage=Stage.DRAFT, tone="calm"),
                Post(id=4, title="four", stage=Stage.ARCHIVED, tone="calm"),
                Post(id=5, title="five", stage=None, tone="calm"),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


@pytest.fixture
async def api(
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    admin = Admin(
        app,
        engine=db,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        locales=LOCALES,
        dashboard=[
            Chart(Post, "By stage", group_by="stage"),
            Chart(Post, "By tone", group_by="tone"),
        ],
    )
    admin.register(PostAdmin)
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


async def _model(api: httpx.AsyncClient, locale: str) -> dict[str, Any]:
    response = await api.get(f"{API}/meta", headers={"accept-language": locale})
    assert response.status_code == 200, response.text
    assert response.headers["content-language"] == locale
    model: dict[str, Any] = next(m for m in response.json()["models"] if m["identity"] == "posts")
    return model


def _pairs(choices: list[dict[str, str]]) -> list[tuple[str, str]]:
    return [(c["value"], c["label"]) for c in choices]


STAGES = {
    "en": [("DRAFT", "Draft"), ("PUBLISHED", "Live"), ("ARCHIVED", "Archived")],
    "uz": [("DRAFT", "Draft"), ("PUBLISHED", "Nashr qilingan"), ("ARCHIVED", "Archived")],
    "ru": [("DRAFT", "Черновик"), ("PUBLISHED", "Опубликован"), ("ARCHIVED", "Archived")],
}
TONES = {
    "en": [("calm", "Calm"), ("loud", "Loud")],
    "uz": [("calm", "Calm"), ("loud", "Baland")],
    "ru": [("calm", "Calm"), ("loud", "Громко")],
}


@pytest.mark.parametrize("locale", LOCALES)
async def test_meta_choices_are_in_the_request_locale(api: httpx.AsyncClient, locale: str) -> None:
    model = await _model(api, locale)
    fields = {f["name"]: f for f in model["fields"]}
    assert _pairs(fields["stage"]["choices"]) == STAGES[locale]
    assert _pairs(fields["tone"]["choices"]) == TONES[locale]
    filters = {f["field"]: f for f in model["list_filter"]}
    assert filters["stage"]["kind"] == "choice"
    assert _pairs(filters["stage"]["choices"]) == STAGES[locale]
    assert _pairs(filters["tone"]["choices"]) == TONES[locale]


@pytest.mark.parametrize("locale", LOCALES)
async def test_chart_points_are_in_the_request_locale(api: httpx.AsyncClient, locale: str) -> None:
    headers = {"accept-language": locale}
    stage = (await api.get(f"{API}/dashboard/0", headers=headers)).json()
    labels = dict(STAGES[locale])
    assert [(p["key"], p["label"], p["value"]) for p in stage["points"]] == [
        ("PUBLISHED", labels["PUBLISHED"], 2),
        ("ARCHIVED", labels["ARCHIVED"], 1),
        ("DRAFT", labels["DRAFT"], 1),
        (None, Text("dashboard.none").render(locale), 1),
    ]
    tone = (await api.get(f"{API}/dashboard/1", headers=headers)).json()
    assert [(p["key"], p["label"]) for p in tone["points"]] == [
        ("calm", "Calm"),
        ("loud", dict(TONES[locale])["loud"]),
    ]


async def test_filters_and_list_data_keep_the_member_names(api: httpx.AsyncClient) -> None:
    russian = {"accept-language": "ru"}
    listed = await api.get(
        f"{API}/models/posts/items", params={"filter[stage]": "PUBLISHED"}, headers=russian
    )
    assert listed.status_code == 200, listed.text
    assert [(r["pk"], r["data"]["stage"]) for r in listed.json()["items"]] == [
        ("1", "PUBLISHED"),
        ("2", "PUBLISHED"),
    ]
    loud = await api.get(f"{API}/models/posts/items", params={"filter[tone]": "loud"})
    assert [r["pk"] for r in loud.json()["items"]] == ["1"]
    # A label is not a value.
    for value in ("Опубликован", "Live", "published"):
        refused = await api.get(f"{API}/models/posts/items", params={"filter[stage]": value})
        assert refused.status_code == 400, value
        assert refused.json()["error"]["code"] == "invalid_query"


async def test_writes_take_member_names_only(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    headers = {CSRF: api.cookies["faststudio_csrftoken"], "accept-language": "ru"}
    created = await api.post(
        f"{API}/models/posts/items",
        json={"id": 9, "title": "new", "stage": "ARCHIVED", "tone": "loud"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["data"]["stage"] == "ARCHIVED"
    for label in ("Опубликован", "Live"):
        refused = await api.patch(
            f"{API}/models/posts/items/9", json={"stage": label}, headers=headers
        )
        assert refused.status_code == 422, label
    async with AsyncSession(db) as session:
        stored = (await session.execute(select(Post.stage, Post.tone).where(Post.id == 9))).one()
    assert tuple(stored) == (Stage.ARCHIVED, "loud")


async def test_exports_keep_writing_values(api: httpx.AsyncClient) -> None:
    response = await api.get(
        f"{API}/models/posts/export",
        params={"format": "csv"},
        headers={"accept-language": "ru"},
    )
    assert response.status_code == 200, response.text
    lines = response.text.removeprefix("\ufeff").splitlines()
    assert lines[0] == "ID,Stage,Tone"  # default_locale headers (ADR-0025 §6)
    assert lines[1:3] == ["1,PUBLISHED,loud", "2,PUBLISHED,calm"]
    assert "Опубликован" not in response.text
    assert "Live" not in response.text
