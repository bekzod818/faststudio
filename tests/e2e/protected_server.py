"""Test-only launcher for the Playwright protected-accounts test (M76). Never packaged.

An admin with a sign-in notice and one protected account (ADR-0031 §1-2),
served with the production CSP, so the E2E test checks the notice on the
sign-in page, the controls the SPA hides for a protected account, and that
the server still refuses a crafted request (409 protected_account).

    uv run python tests/e2e/protected_server.py --port 4182

Needs FASTSTUDIO_SECRET_KEY and FASTSTUDIO_EXAMPLE_ADMIN_USERNAME/PASSWORD.
The protected account `demo` signs in with `DEMO_PASSWORD` (a throwaway
database; frontend/e2e/protected.spec.ts uses the same test-only value).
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

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "e2e-demo-only-password"
#: Line breaks are kept (pre-line); the markup must show as text, never as HTML.
NOTICE = (
    f"Demo: sign in as {DEMO_USERNAME} / {DEMO_PASSWORD}\n"
    "Data resets every 30 minutes. <b>Not bold</b>"
)


class Base(DeclarativeBase):
    pass


class Staff(Base):
    __tablename__ = "staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    session_token: Mapped[str | None] = mapped_column(String(64), default=None)
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=True)


class StaffAdmin(ModelAdmin, model=Staff):
    identity = "staff"
    list_display = ("id", "username", "is_active", "is_admin")
    exclude = ("password_hash", "session_token")
    can_create = False  # accounts are seeded below
    actions = ("delete_selected",)


def build(database_url: str, admin_user: tuple[str, str] | None) -> FastAPI:
    engine = create_async_engine(database_url)
    maker = async_sessionmaker(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with maker() as session:
            # id 1: the protected demo account; id 2: an ordinary one.
            session.add(
                Staff(id=1, username=DEMO_USERNAME, password_hash=hash_password(DEMO_PASSWORD))
            )
            session.add(Staff(id=2, username="clerk", password_hash=hash_password(DEMO_PASSWORD)))
            if admin_user is not None:
                session.add(
                    Staff(id=3, username=admin_user[0], password_hash=hash_password(admin_user[1]))
                )
            await session.commit()
        yield
        await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    admin = Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(
            Staff,
            password_endpoints=True,
            session_token_field="session_token",
            protected_usernames=(DEMO_USERNAME,),
        ),
        title="Kiosk",
        login_notice=NOTICE,
    )
    admin.register(StaffAdmin)
    return app


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4182)
    args = parser.parse_args()
    username = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME")
    password = os.environ.get("FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD")
    admin_user = (username, password) if username and password else None
    with tempfile.TemporaryDirectory(prefix="faststudio-protected-e2e-") as workdir:
        app = build(f"sqlite+aiosqlite:///{workdir}/protected.db", admin_user)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
