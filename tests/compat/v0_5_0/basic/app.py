"""The example application.

    export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    python -m examples.basic   # first start creates the tables; Ctrl-C
    faststudio createadmin --app tests.compat.v0_5_0.basic.app:create_app --username admin
    python -m examples.basic   # or: uvicorn tests.compat.v0_5_0.basic.app:create_app --factory

The database defaults to ``./example.db`` (``FASTSTUDIO_EXAMPLE_DATABASE_URL``
overrides it) and is filled with demo data on first start.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import ClassVar

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.compat.v0_5_0.basic.db import create_or_update_admin, create_tables, seed_demo_data
from tests.compat.v0_5_0.basic.models import (
    Category,
    Product,
    StockLevel,
    Tag,
    Task,
    TaskAssignment,
    User,
)
from faststudio import Admin, ModelAdmin, ModelUserBackend
from faststudio.dashboard import Chart, Metric, RecentRecords
from faststudio.storage import LocalStorage, Upload

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./example.db"
DEFAULT_UPLOADS = "./example-uploads"


class UserAdmin(ModelAdmin, model=User):
    list_display = ("id", "username", "email", "is_active", "is_admin")
    search_fields = ("username", "email")
    list_filter = ("is_active", "is_admin")
    # Never show or accept password hashes. Accounts (and passwords) are
    # created with `faststudio createadmin --app tests.compat.v0_5_0.basic.app:create_app`.
    exclude = ("password_hash",)
    readonly_fields = ("created_at",)
    can_create = False


class CategoryAdmin(ModelAdmin, model=Category):
    list_display = ("id", "name")
    search_fields = ("name",)
    # A panel of this category's products on its record page.
    related = ("products",)


class ProductAdmin(ModelAdmin, model=Product):
    list_display = (
        "id",
        "name",
        "price",
        "in_stock",
        "status",
        "category_id",
        "photo",
        "created_at",
    )
    search_fields = ("name",)
    list_filter = ("in_stock", "status")
    ordering = ("id",)
    page_size = 10
    column_labels: ClassVar[dict[str, str]] = {"sku": "SKU"}
    related = ("stock_levels",)
    # Export buttons on the list (CSV; Excel with `faststudio[excel]`).
    can_export = True
    export_fields = ("id", "sku", "name", "price", "in_stock", "category_id")
    # File and image uploads, kept by Admin(storage=...).
    uploads: ClassVar[dict[str, Upload]] = {
        "photo": Upload(kind="image", max_bytes=2 * 1024 * 1024),
        "manual": Upload(accept=("application/pdf",), max_bytes=5 * 1024 * 1024),
    }


class TaskAdmin(ModelAdmin, model=Task):
    list_display = ("id", "title", "done", "priority", "category_id")
    search_fields = ("title",)
    list_filter = ("done", "status")
    readonly_fields = ("created_at",)
    # Edited as a searchable multi-select; at most 20 tags per task.
    many_to_many = ("tags",)
    many_to_many_limits: ClassVar[dict[str, int]] = {"tags": 20}
    # Assignments carry a role, so they are a model of their own (below).
    related = ("assignments",)


class TagAdmin(ModelAdmin, model=Tag):
    list_display = ("id", "name")
    search_fields = ("name",)


class StockLevelAdmin(ModelAdmin, model=StockLevel):
    # Both key columns are listed first by default; set on create, never changed.
    list_display = ("product_id", "warehouse", "quantity")
    search_fields = ("warehouse",)
    # Bulk actions select rows by their composite keys.
    actions = ("delete_selected",)


class TaskAssignmentAdmin(ModelAdmin, model=TaskAssignment):
    list_display = ("task_id", "user_id", "role")
    list_filter = ("role",)


def dashboard() -> list[Metric | RecentRecords | Chart]:
    """The home page widgets (ADR-0024), computed by FastStudio, in this order."""
    return [
        Metric(Product, "Products"),
        # `where` keys must be in the model's list_filter.
        Metric(Product, "In stock", where={"in_stock": True}),
        # A Numeric(10, 2) column: a decimal string at the column's scale.
        Metric(Product, "Average price", aggregate="avg", field="price"),
        RecentRecords(
            Product,
            "Latest products",
            ordering=["-created_at"],
            fields=["name", "price", "status", "category_id"],
        ),
        Chart(Product, "Products by category", group_by="category_id"),
        # Products without a status are the "(none)" bar.
        Chart(Product, "Products by status", group_by="status"),
        # The demo products are dated January 2026; months without rows show 0.
        # 36 months keep them in view until the end of 2028.
        Chart(
            Product,
            "Products added per month",
            group_by="created_at",
            bucket="month",
            kind="line",
            limit=36,
        ),
    ]


def create_app(
    database_url: str | None = None,
    *,
    bootstrap_admin: tuple[str, str] | None = None,
    uploads_dir: str | None = None,
) -> FastAPI:
    """Build the example app.

    ``bootstrap_admin`` (username, password) creates or resets that admin at
    startup; it exists for throwaway demo/test databases (see ``__main__``).
    Uploaded files go to ``uploads_dir`` (default ``./example-uploads``, or
    ``FASTSTUDIO_EXAMPLE_UPLOADS``); it must not be served by a web server.
    """
    root = Path(uploads_dir or os.environ.get("FASTSTUDIO_EXAMPLE_UPLOADS", DEFAULT_UPLOADS))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    engine = create_async_engine(
        database_url or os.environ.get("FASTSTUDIO_EXAMPLE_DATABASE_URL", DEFAULT_DATABASE_URL),
        # Keep bound values (e.g. password hashes) out of error messages and logs.
        hide_parameters=True,
    )
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            await create_tables(engine)
            await seed_demo_data(session_maker)
            if bootstrap_admin is not None:
                await create_or_update_admin(session_maker, *bootstrap_admin)
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="FastStudio example", lifespan=lifespan)

    @app.get("/", include_in_schema=False)
    async def home() -> RedirectResponse:
        return RedirectResponse("/admin/")

    # secret_key comes from FASTSTUDIO_SECRET_KEY; startup fails without one.
    admin = Admin(
        app,
        session_maker=session_maker,
        auth_backend=ModelUserBackend(User),
        storage=LocalStorage(root),
        dashboard=dashboard(),
    )
    for model_admin in (
        UserAdmin,
        CategoryAdmin,
        ProductAdmin,
        TaskAdmin,
        TagAdmin,
        StockLevelAdmin,
        TaskAssignmentAdmin,
    ):
        admin.register(model_admin)
    return app
