"""The example application.

    export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    python -m examples.rbac   # first start creates the tables and demo articles; Ctrl-C
    faststudio createadmin --app tests.compat.v0_3_1.rbac.app:create_app --username admin
    faststudio syncpermissions --app tests.compat.v0_3_1.rbac.app:create_app
    python -m examples.rbac   # http://127.0.0.1:8000/admin

The database defaults to ``./rbac-example.db`` (``FASTSTUDIO_EXAMPLE_DATABASE_URL``
overrides it). Tables are created at startup to keep the example short; a
real application creates them with its migrations (docs/auth.md).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, ClassVar

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from starlette.requests import Request

from tests.compat.v0_3_1.rbac.models import Article, Base, audit, auth
from faststudio import Admin, ModelAdmin, has_perm
from faststudio.actions import ActionRefused, action
from faststudio.auth.passwords import hash_password_async
from faststudio.contrib.audit import DatabaseAuditSink, audit_admin
from faststudio.contrib.auth import DatabaseAuthBackend

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./rbac-example.db"
DEMO_ARTICLES = (
    ("Welcome", "Readers can open this, editors can change it.", True),
    ("Draft: release notes", "Only editors see the edit form.", False),
    ("Style guide", "Published articles need the publish permission to edit.", True),
)


@action(label="Publish", permission="publish", confirm="Publish now? Readers will see it.")
async def publish(_request: Request, _session: AsyncSession, objects: Sequence[Article]) -> str:
    """Publish articles; needs "articles.publish" (the codename is the grant)."""
    if any(not article.body.strip() for article in objects):
        raise ActionRefused("Articles without a body cannot be published.")
    for article in objects:
        article.published = True
    count = len(objects)
    return f"{count} article published." if count == 1 else f"{count} articles published."


class ArticleAdmin(ModelAdmin, model=Article):
    list_display = ("id", "title", "published", "created_at")
    search_fields = ("title",)
    list_filter = ("published",)
    readonly_fields = ("created_at",)
    #: A custom codename, "articles.publish", next to view/create/edit/delete.
    extra_permissions: ClassVar[dict[str, str]] = {"publish": "Publish articles"}
    #: Bulk actions on selected rows (and row actions on a record's page).
    actions = (publish, "delete_selected")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        """Admins who may neither edit nor publish see only published articles (ADR-0014)."""
        if await has_perm(request, "articles.edit") or await has_perm(request, "articles.publish"):
            return None
        return Article.published.is_(True)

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
        # Records who changed what; the "Audit log" page shows it (ADR-0016).
        audit_log=DatabaseAuditSink(audit),
    )
    admin.register(ArticleAdmin)
    admin.register(audit_admin(audit))
    return app
