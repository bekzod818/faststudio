"""The example application.

    export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    python -m examples.basic   # first start creates the tables; Ctrl-C
    faststudio createadmin --app tests.compat.v1_1_2.basic.app:create_app --username admin
    python -m examples.basic   # or: uvicorn tests.compat.v1_1_2.basic.app:create_app --factory

The database defaults to ``./example.db`` (``FASTSTUDIO_EXAMPLE_DATABASE_URL``
overrides it) and is filled with demo data on first start.
"""

from __future__ import annotations

import enum
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import ClassVar

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.compat.v1_1_2.basic.db import create_or_update_admin, create_tables, seed_demo_data
from tests.compat.v1_1_2.basic.models import (
    Category,
    Product,
    Status,
    StockLevel,
    Tag,
    Task,
    TaskAssignment,
    User,
)
from faststudio import Admin, ModelAdmin, ModelUserBackend
from faststudio.dashboard import Chart, Metric, RecentRecords
from faststudio.i18n import LocalizedText
from faststudio.storage import LocalStorage, Upload
from faststudio.theme import Theme

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./example.db"
DEFAULT_UPLOADS = "./example-uploads"
#: The admin speaks English, Uzbek and Russian; the browser's language picks
#: one on the first visit, and the switcher in the account bar changes it.
LOCALES = ("en", "uz", "ru")
#: The example's own logo, dark-mode logo and favicon (ADR-0026).
BRANDING = Path(__file__).parent / "branding"


def theme() -> Theme:
    """The example's brand: a teal primary per mode, with the logos and favicon.

    Each primary passes 4.5:1 against its background (`#0f766e` on light,
    `#2dd4bf` on dark). The logos are SVG with presentation attributes
    (`fill="..."`), not `<style>`. No font is set: the system stack stays.
    """
    return Theme(
        primary="#0f766e",
        primary_dark="#2dd4bf",
        logo=BRANDING / "logo.svg",
        logo_dark=BRANDING / "logo-dark.svg",
        favicon=BRANDING / "favicon.png",
    )


def _t(en: str, uz: str, ru: str) -> LocalizedText:
    """One text per locale (ADR-0025); the English text is FastStudio's own label."""
    return {"en": en, "uz": uz, "ru": ru}


_ID = _t("ID", "ID", "ID")
_NAME = _t("Name", "Nomi", "Название")
_CREATED_AT = _t("Created at", "Yaratilgan vaqti", "Создано")
_STATUS = _t("Status", "Holati", "Статус")
_CATEGORY = _t("Category", "Toifa", "Категория")
# Enum choices per locale (ADR-0033). Only labels: filters, writes and exports
# keep the member names (`PUBLISHED`).
_STATUS_LABELS: dict[enum.Enum | str, LocalizedText] = {
    Status.DRAFT: _t("Draft", "Qoralama", "Черновик"),
    Status.PUBLISHED: _t("Published", "Nashr qilingan", "Опубликован"),
    Status.ARCHIVED: _t("Archived", "Arxivlangan", "В архиве"),
}


class UserAdmin(ModelAdmin, model=User):
    name = _t("User", "Foydalanuvchi", "Пользователь")
    name_plural = _t("Users", "Foydalanuvchilar", "Пользователи")
    column_labels: ClassVar[dict[str, LocalizedText]] = {
        "id": _ID,
        "username": _t("Username", "Foydalanuvchi nomi", "Имя пользователя"),
        "email": _t("Email", "E-pochta", "Эл. почта"),
        "is_active": _t("Is active", "Faol", "Активен"),
        "is_admin": _t("Is admin", "Administrator", "Администратор"),
        "created_at": _CREATED_AT,
    }
    list_display = ("id", "username", "email", "is_active", "is_admin")
    search_fields = ("username", "email")
    list_filter = ("is_active", "is_admin")
    # Never show or accept password hashes. Accounts (and passwords) are
    # created with `faststudio createadmin --app tests.compat.v1_1_2.basic.app:create_app`.
    exclude = ("password_hash",)
    readonly_fields = ("created_at",)
    can_create = False


class CategoryAdmin(ModelAdmin, model=Category):
    name = _t("Category", "Toifa", "Категория")
    name_plural = _t("Categories", "Toifalar", "Категории")
    column_labels: ClassVar[dict[str, LocalizedText]] = {
        "id": _ID,
        "name": _NAME,
        "description": _t("Description", "Tavsif", "Описание"),
    }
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
    # Boolean and enum selects, a picker of categories (the foreign key, named
    # by its column), and from/to ranges of datetimes and prices (ADR-0032).
    list_filter = ("in_stock", "status", "category_id", "created_at", "price")
    ordering = ("id",)
    page_size = 10
    name = _t("Product", "Mahsulot", "Товар")
    name_plural = _t("Products", "Mahsulotlar", "Товары")
    column_labels: ClassVar[dict[str, LocalizedText]] = {
        "id": _ID,
        "name": _NAME,
        "sku": "SKU",  # a plain string is the same in every locale
        "price": _t("Price", "Narxi", "Цена"),
        "in_stock": _t("In stock", "Mavjud", "В наличии"),
        "status": _STATUS,
        "category_id": _CATEGORY,
        "attributes": _t("Attributes", "Xususiyatlar", "Атрибуты"),
        "created_at": _CREATED_AT,
        "photo": _t("Photo", "Rasm", "Фото"),
        "manual": _t("Manual", "Qoʻllanma", "Инструкция"),
    }
    choice_labels: ClassVar[dict[str, dict[enum.Enum | str, LocalizedText]]] = {
        "status": _STATUS_LABELS
    }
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
    name = _t("Task", "Vazifa", "Задача")
    name_plural = _t("Tasks", "Vazifalar", "Задачи")
    column_labels: ClassVar[dict[str, LocalizedText]] = {
        "id": _ID,
        "title": _t("Title", "Sarlavha", "Название"),
        "done": _t("Done", "Bajarildi", "Выполнено"),
        "priority": _t("Priority", "Ustuvorlik", "Приоритет"),
        "estimate": _t("Estimate", "Taxminiy vaqt", "Оценка"),
        "due": _t("Due", "Muddat", "Срок"),
        "status": _STATUS,
        "category_id": _CATEGORY,
        "notes": _t("Notes", "Izohlar", "Заметки"),
        "created_at": _CREATED_AT,
        "tags": _t("Tags", "Teglar", "Теги"),
    }
    list_display = ("id", "title", "done", "priority", "category_id")
    search_fields = ("title",)
    list_filter = ("done", "status", "due")  # `due`: a date range
    choice_labels: ClassVar[dict[str, dict[enum.Enum | str, LocalizedText]]] = {
        "status": _STATUS_LABELS
    }
    readonly_fields = ("created_at",)
    # Edited as a searchable multi-select; at most 20 tags per task.
    many_to_many = ("tags",)
    many_to_many_limits: ClassVar[dict[str, int]] = {"tags": 20}
    # Assignments carry a role, so they are a model of their own (below).
    related = ("assignments",)


class TagAdmin(ModelAdmin, model=Tag):
    name = _t("Tag", "Teg", "Тег")
    name_plural = _t("Tags", "Teglar", "Теги")
    column_labels: ClassVar[dict[str, LocalizedText]] = {"id": _ID, "name": _NAME}
    list_display = ("id", "name")
    search_fields = ("name",)


class StockLevelAdmin(ModelAdmin, model=StockLevel):
    name = _t("Stock level", "Ombor qoldigʻi", "Остаток")
    name_plural = _t("Stock levels", "Ombor qoldiqlari", "Остатки")
    column_labels: ClassVar[dict[str, LocalizedText]] = {
        "product_id": _t("Product", "Mahsulot", "Товар"),
        "warehouse": _t("Warehouse", "Ombor", "Склад"),
        "quantity": _t("Quantity", "Miqdor", "Количество"),
    }
    # Both key columns are listed first by default; set on create, never changed.
    list_display = ("product_id", "warehouse", "quantity")
    search_fields = ("warehouse",)
    # Bulk actions select rows by their composite keys.
    actions = ("delete_selected",)


class TaskAssignmentAdmin(ModelAdmin, model=TaskAssignment):
    name = _t("Task assignment", "Biriktirish", "Назначение")
    name_plural = _t("Task assignments", "Biriktirishlar", "Назначения")
    column_labels: ClassVar[dict[str, LocalizedText]] = {
        "task_id": _t("Task", "Vazifa", "Задача"),
        "user_id": _t("User", "Foydalanuvchi", "Пользователь"),
        "role": _t("Role", "Rol", "Роль"),
    }
    list_display = ("task_id", "user_id", "role")
    list_filter = ("role",)
    # A member name works as a key too.
    choice_labels: ClassVar[dict[str, dict[enum.Enum | str, LocalizedText]]] = {
        "role": {
            "OWNER": _t("Owner", "Egasi", "Владелец"),
            "REVIEWER": _t("Reviewer", "Tekshiruvchi", "Рецензент"),
            "WATCHER": _t("Watcher", "Kuzatuvchi", "Наблюдатель"),
        },
    }


def dashboard() -> list[Metric | RecentRecords | Chart]:
    """The home page widgets (ADR-0024), computed by FastStudio, in this order."""
    return [
        Metric(Product, _t("Products", "Mahsulotlar", "Товары")),
        # `where` keys must be in the model's list_filter.
        Metric(Product, _t("In stock", "Mavjud", "В наличии"), where={"in_stock": True}),
        # A Numeric(10, 2) column: a decimal string at the column's scale.
        Metric(
            Product,
            _t("Average price", "Oʻrtacha narx", "Средняя цена"),
            aggregate="avg",
            field="price",
        ),
        RecentRecords(
            Product,
            _t("Latest products", "Soʻnggi mahsulotlar", "Последние товары"),
            ordering=["-created_at"],
            fields=["name", "price", "status", "category_id"],
        ),
        Chart(
            Product,
            _t("Products by category", "Toifalar boʻyicha mahsulotlar", "Товары по категориям"),
            group_by="category_id",
        ),
        # Products without a status are the "(none)" bar.
        Chart(
            Product,
            _t("Products by status", "Holat boʻyicha mahsulotlar", "Товары по статусам"),
            group_by="status",
        ),
        # The demo products are dated January 2026; months without rows show 0.
        # 36 months keep them in view until the end of 2028.
        Chart(
            Product,
            _t(
                "Products added per month",
                "Oyma-oy qoʻshilgan mahsulotlar",
                "Новые товары по месяцам",
            ),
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
        locales=LOCALES,
        theme=theme(),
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
