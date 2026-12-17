"""Test-only launcher for the Playwright theme test (M55). Never packaged.

An admin with a theme (ADR-0026): a primary color per mode, a font family,
a favicon and SVG logos, served with the production CSP. The light logo
styles itself with a `style=` attribute and a `<style>` element, the forms
the sandbox CSP could block in an image, so the E2E test proves an SVG logo
still renders (ADR-0026 §3). The dark logo uses presentation attributes.

    uv run python tests/e2e/theme_server.py --port 4179

Needs FASTSTUDIO_SECRET_KEY and FASTSTUDIO_EXAMPLE_ADMIN_USERNAME/PASSWORD.
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
import tempfile
import zlib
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
from faststudio.theme import Theme

PRIMARY = "#7c3aed"
PRIMARY_DARK = "#c4b5fd"
FONT_FAMILY = "Fs Theme Test"

#: 120x40: the size the test reads back as the image's natural size.
LOGO = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="120" height="40" viewBox="0 0 120 40">
  <style>.mark { fill: #7c3aed; }</style>
  <rect class="mark" x="0" y="0" width="40" height="40" rx="8"/>
  <circle cx="80" cy="20" r="16" style="fill: #5b21b6"/>
</svg>
"""
#: 96x32, so the test can tell the dark logo from the light one.
LOGO_DARK = """<svg xmlns="http://www.w3.org/2000/svg" width="96" height="32" viewBox="0 0 96 32">
  <rect x="0" y="0" width="32" height="32" rx="6" fill="#c4b5fd"/>
  <circle cx="64" cy="16" r="12" fill="#ede9fe"/>
</svg>
"""


def _png(size: int, rgb: tuple[int, int, int]) -> bytes:
    """A solid square PNG (stdlib only)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    rows = b"".join(b"\x00" + bytes(rgb) * size for _ in range(size))
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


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
    list_display = ("id", "text")


def theme(directory: Path) -> Theme:
    files = {
        "logo.svg": LOGO.encode(),
        "logo-dark.svg": LOGO_DARK.encode(),
        "favicon.png": _png(16, (0x7C, 0x3A, 0xED)),
    }
    for name, data in files.items():
        (directory / name).write_bytes(data)
    return Theme(
        primary=PRIMARY,
        primary_dark=PRIMARY_DARK,
        logo=directory / "logo.svg",
        logo_dark=directory / "logo-dark.svg",
        favicon=directory / "favicon.png",
        font_family=FONT_FAMILY,
    )


def build(database_url: str, admin_user: tuple[str, str] | None, branding: Path) -> FastAPI:
    engine = create_async_engine(database_url)
    maker = async_sessionmaker(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        if admin_user is not None:
            async with maker() as session:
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
        title="Violet Desk",
        theme=theme(branding),
    )
    admin.register(NoteAdmin)
    return app


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4179)
    args = parser.parse_args()
    username = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME")
    password = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD")
    admin_user = (username, password) if username and password else None
    with tempfile.TemporaryDirectory(prefix="faststudio-theme-e2e-") as workdir:
        app = build(f"sqlite+aiosqlite:///{workdir}/theme.db", admin_user, Path(workdir))
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
