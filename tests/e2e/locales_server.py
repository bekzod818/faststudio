"""Test-only launcher for the Playwright locale test (M52). Never packaged.

An admin with three locales and host labels per locale, served with the
production CSP, so the E2E test checks the language switcher, the
`Accept-Language` the SPA sends and the choice kept across a reload.

    uv run python tests/e2e/locales_server.py --port 4178

Needs FASTSTUDIO_SECRET_KEY and FASTSTUDIO_EXAMPLE_ADMIN_USERNAME/PASSWORD.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from sqlalchemy import String
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the repository root

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password


class Base(DeclarativeBase):
    pass


class Staff(Base):
    __tablename__ = "staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=True)


class Note(Base):
    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(String(80))


class NoteAdmin(ModelAdmin, model=Note):
    identity = "notes"
    name = {"en": "Note", "uz": "Eslatma", "ru": "Заметка"}  # noqa: RUF012
    name_plural = {"en": "Notes", "uz": "Eslatmalar", "ru": "Заметки"}  # noqa: RUF012
    column_labels = {"text": {"en": "Text", "uz": "Matn", "ru": "Текст"}}  # noqa: RUF012
    list_display = ("id", "text")
    search_fields = ("text",)
    actions = ("delete_selected",)  # selection only; the E2E test never runs it


def build(database_url: str, admin_user: tuple[str, str] | None) -> FastAPI:
    engine = create_async_engine(database_url)
    maker = async_sessionmaker(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with maker() as session:
            # Five notes; searching "Apple" finds 3 and "Bread" finds 1, so the
            # Russian list total shows its one, few and many forms.
            texts = ("Apple pie", "Apple tart", "Apple jam", "Bread", "Butter")
            session.add_all([Note(id=key, text=text) for key, text in enumerate(texts, 1)])
            if admin_user is not None:
                session.add(
                    Staff(username=admin_user[0], password_hash=hash_password(admin_user[1]))
                )
            await session.commit()
        yield
        await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    admin = Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(Staff),
        title={"en": "Notebook", "uz": "Daftar", "ru": "Блокнот"},
        locales=("en", "uz", "ru"),
    )
    admin.register(NoteAdmin)
    return app


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4178)
    args = parser.parse_args()
    username = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME")
    password = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD")
    admin_user = (username, password) if username and password else None
    with tempfile.TemporaryDirectory(prefix="faststudio-locales-e2e-") as workdir:
        app = build(f"sqlite+aiosqlite:///{workdir}/locales.db", admin_user)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
