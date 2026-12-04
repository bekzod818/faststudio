"""Test-only launcher for the Playwright widget test (M30). Never packaged.

A small app with widget hints and the opt-in ``TIME`` adapter, served with
the production CSP, so the E2E test checks links, colour swatches and time
inputs in a real browser.

    uv run python tests/e2e/widgets_server.py --port 4176

Needs FASTSTUDIO_SECRET_KEY and FASTSTUDIO_EXAMPLE_ADMIN_USERNAME/PASSWORD.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from sqlalchemy import String, Time
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the repository root

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from faststudio.fields import TIME


class Base(DeclarativeBase):
    pass


class Staff(Base):
    __tablename__ = "staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=True)


class Shop(Base):
    __tablename__ = "shops"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    site: Mapped[str | None] = mapped_column(String(200))
    contact: Mapped[str | None] = mapped_column(String(200))
    tint: Mapped[str | None] = mapped_column(String(7))
    opens: Mapped[time | None] = mapped_column(Time)


class ShopAdmin(ModelAdmin, model=Shop):
    identity = "shops"
    list_display = ("id", "name", "site", "contact", "tint", "opens")
    widgets = {"site": "url", "contact": "email", "tint": "color"}  # noqa: RUF012


SHOPS = [
    Shop(
        id=1,
        name="Safe",
        site="https://example.com/a",
        contact="ann@example.com",
        tint="#12ab9f",
        opens=time(9, 30),
    ),
    Shop(
        id=2,
        name="Hostile",
        site="javascript:alert(1)",
        contact="x@y.z%0D%0ABcc:a@b.c",
        tint="red;background:url(x)",
        opens=None,
    ),
]


def build(database_url: str, admin_user: tuple[str, str] | None) -> FastAPI:
    engine = create_async_engine(database_url)
    maker = async_sessionmaker(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with maker() as session:
            session.add_all(SHOPS)
            if admin_user is not None:
                session.add(
                    Staff(username=admin_user[0], password_hash=hash_password(admin_user[1]))
                )
            await session.commit()
        yield
        await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    admin = Admin(app, engine=engine, auth_backend=ModelUserBackend(Staff), field_adapters=[TIME])
    admin.register(ShopAdmin)
    return app


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4176)
    args = parser.parse_args()
    username = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME")
    password = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD")
    admin_user = (username, password) if username and password else None
    with tempfile.TemporaryDirectory(prefix="faststudio-widgets-e2e-") as workdir:
        app = build(f"sqlite+aiosqlite:///{workdir}/widgets.db", admin_user)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
