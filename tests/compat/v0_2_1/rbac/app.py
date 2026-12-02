"""The example application.

    export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    python -m examples.rbac   # first start creates the tables and demo articles; Ctrl-C
    faststudio createadmin --app tests.compat.v0_2_1.rbac.app:create_app --username admin
    faststudio syncpermissions --app tests.compat.v0_2_1.rbac.app:create_app
    python -m examples.rbac   # http://127.0.0.1:8000/admin

The database defaults to ``./rbac-example.db`` (``FASTSTUDIO_EXAMPLE_DATABASE_URL``
overrides it). Tables are created at startup to keep the example short; a
real application creates them with its migrations (docs/auth.md).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, ClassVar

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from starlette.requests import Request

from tests.compat.v0_2_1.rbac.models import Article, Base, auth
from faststudio import Admin, ModelAdmin, has_perm
from faststudio.auth.passwords import hash_password_async
from faststudio.contrib.auth import DatabaseAuthBackend

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./rbac-example.db"
DEMO_ARTICLES = (
    ("Welcome", "Readers can open this, editors can change it.", True),
    ("Draft: release notes", "Only editors see the edit form.", False),
    ("Style guide", "Published articles need the publish permission to edit.", True),
)


class ArticleAdmin(ModelAdmin, model=Article):
    list_display = ("id", "title", "published", "created_at")
    search_fields = ("title",)
    list_filter = ("published",)
    readonly_fields = ("created_at",)
    #: A custom codename, "articles.publish", next to view/create/edit/delete.
    extra_permissions: ClassVar[dict[str, str]] = {"publish": "Publish articles"}

    @classmethod
    async def has_edit_permission(cls, request: Request, obj: Any = None) -> bool:  # noqa: ANN401
        """Editing a published article also needs "articles.publish"."""
        if obj is not None and obj.published and not await has_perm(request, "articles.publish"):
            return False
        return await super().has_edit_permission(request, obj)


async def _create_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def _seed(session_maker: async_sessionmaker[Any]) -> None:
    async with session_maker() as session, session.begin():
        if await session.scalar(select(func.count()).select_from(Article)):
            return
        session.add_all(
            Article(title=title, body=body, published=published)
            for title, body, published in DEMO_ARTICLES
        )


async def _create_superuser(
    session_maker: async_sessionmaker[Any], username: str, password: str
) -> None:
    """Create (or reset) a superuser; for throwaway demo and test databases only."""
    password_hash = await hash_password_async(password)
    async with session_maker() as session, session.begin():
        user = await session.scalar(select(auth.user).where(auth.user.username == username))
        if user is None:
            user = auth.user(username=username)
            session.add(user)
        user.password_hash = password_hash
        user.is_active = True
        user.is_superuser = True


def create_app(
    database_url: str | None = None,
    *,
    bootstrap_superuser: tuple[str, str] | None = None,
) -> FastAPI:
    """Build the example app.

    ``bootstrap_superuser`` (username, password) creates or resets that
    superuser at startup; it exists for throwaway databases (see ``__main__``).
    Real deployments use ``faststudio createadmin``.
    """
    engine = create_async_engine(
        database_url or os.environ.get("FASTSTUDIO_EXAMPLE_DATABASE_URL", DEFAULT_DATABASE_URL),
        hide_parameters=True,  # keep bound values (password hashes) out of logs
    )
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            await _create_tables(engine)
            await _seed(session_maker)
            if bootstrap_superuser is not None:
                await _create_superuser(session_maker, *bootstrap_superuser)
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="FastStudio RBAC example", lifespan=lifespan)

    @app.get("/", include_in_schema=False)
    async def home() -> RedirectResponse:
        return RedirectResponse("/admin/")

    # secret_key comes from FASTSTUDIO_SECRET_KEY. contrib.auth registers the
    # users, groups and permissions admins; the permission rows are created on
    # the first admin request (or with `faststudio syncpermissions`).
    admin = Admin(
        app,
        session_maker=session_maker,
        auth_backend=DatabaseAuthBackend(auth),
        sync_permissions_on_startup=True,
    )
    admin.register(ArticleAdmin)
    return app
