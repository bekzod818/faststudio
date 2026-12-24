"""The example application: an existing sync SQLAlchemy app adopting FastStudio.

    export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    python -m examples.sync   # first start creates the tables and demo data; Ctrl-C
    faststudio createadmin --app tests.compat.v0_7_1.sync.app:create_app --username admin
    python -m examples.sync   # http://127.0.0.1:8000/admin

The database defaults to ``./sync-example.db``
(``FASTSTUDIO_EXAMPLE_DATABASE_URL`` overrides it with any sync URL, such as
``postgresql+psycopg2://...``). Tables are created at startup to keep the
example short; a real application uses its migrations.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import Engine, create_engine, event, func, make_url, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker
from starlette.requests import Request

from tests.compat.v0_7_1.sync.models import Author, Base, Book, Genre, Loan, User
from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from faststudio.actions import action

DEFAULT_DATABASE_URL = "sqlite:///./sync-example.db"


# ------------------------------------------------------------------ the host app's own code


def _enforce_foreign_keys(dbapi_connection: Any, _record: Any) -> None:  # noqa: ANN401
    """SQLite ignores foreign keys unless each connection turns them on."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def build_engine(url: str) -> Engine:
    """The application's one engine; FastStudio checks connections out of its pool."""
    sqlite = make_url(url).get_backend_name() == "sqlite"
    # A file SQLite database needs no connect_args: SQLAlchemy already opens
    # it with check_same_thread=False, which FastStudio's worker threads need.
    engine = create_engine(
        url,
        hide_parameters=True,  # keep bound values (password hashes) out of logs
    )
    if sqlite:
        # On the engine itself, not on a wrapper: pool events apply to admin
        # connections too (docs/sync-engines.md).
        event.listen(engine, "connect", _enforce_foreign_keys)
    return engine


def return_loans(session: Session, loans: Sequence[Loan], on: date) -> int:
    """Mark loans returned on `on`; loans already returned keep their date.

    Plain sync service code, as the application already has it. The admin
    action below calls it unchanged with ``await session.run_sync(...)``.
    """
    returned = [loan for loan in loans if loan.returned_on is None]
    for loan in returned:
        loan.returned_on = on
    session.flush()
    return len(returned)


def get_session(request: Request) -> Iterator[Session]:
    """A FastAPI dependency: one Session per request, from the app's sessionmaker."""
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


class BookOut(BaseModel):
    id: int
    title: str
    author: str
    on_loan: bool


# ------------------------------------------------------------------ the admin


@action(label="Mark returned", permission="edit")
async def mark_returned(_request: Request, session: AsyncSession, objects: Sequence[Loan]) -> str:
    """Hooks and actions get an AsyncSession; `run_sync` hands sync code its Session."""
    count = await session.run_sync(return_loans, objects, datetime.now(UTC).date())
    return "1 loan marked returned." if count == 1 else f"{count} loans marked returned."


class AuthorAdmin(ModelAdmin, model=Author):
    identity = "authors"
    list_display = ("id", "name", "born")
    search_fields = ("name",)
    ordering = ("name",)
    #: A panel listing the author's books on their page (ADR-0021).
    related = ("books",)


class BookAdmin(ModelAdmin, model=Book):
    identity = "books"
    list_display = ("id", "title", "author_id", "genre", "published_on", "in_print")
    search_fields = ("title",)
    list_filter = ("genre", "in_print")
    ordering = ("title",)


class LoanAdmin(ModelAdmin, model=Loan):
    identity = "loans"
    list_display = ("id", "book_id", "borrower", "loaned_on", "due_on", "returned_on")
    search_fields = ("borrower",)
    actions = (mark_returned,)


# ------------------------------------------------------------------ setup


def _seed(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session, session.begin():
        if session.scalar(select(func.count()).select_from(Author)):
            return
        herbert = Author(id=1, name="Frank Herbert", born=date(1920, 10, 8))
        le_guin = Author(id=2, name="Ursula K. Le Guin", born=date(1929, 10, 21))
        oliver = Author(id=3, name="Mary Oliver", born=date(1935, 9, 10))
        dune = Book(
            title="Dune", author=herbert, genre=Genre.FICTION, published_on=date(1965, 8, 1)
        )
        earthsea = Book(
            title="A Wizard of Earthsea",
            author=le_guin,
            genre=Genre.FICTION,
            published_on=date(1968, 11, 1),
        )
        devotions = Book(
            title="Devotions", author=oliver, genre=Genre.POETRY, published_on=date(2017, 10, 10)
        )
        session.add_all(
            [
                dune,
                Book(title="Dune Messiah", author=herbert, genre=Genre.FICTION),
                earthsea,
                Book(
                    title="The Dispossessed",
                    author=le_guin,
                    genre=Genre.FICTION,
                    published_on=date(1974, 5, 1),
                    in_print=False,
                ),
                devotions,
            ]
        )
        session.flush()  # books before the loans that reference them
        session.add_all(
            [
                Loan(book=dune, borrower="Ada", loaned_on=date(2026, 11, 2)),
                Loan(
                    book=earthsea,
                    borrower="Grace",
                    loaned_on=date(2026, 11, 15),
                    due_on=date(2026, 12, 13),
                ),
                Loan(
                    book=devotions,
                    borrower="Alan",
                    loaned_on=date(2026, 10, 1),
                    due_on=date(2026, 10, 29),
                    returned_on=date(2026, 10, 20),
                ),
            ]
        )


def _create_admin(session_factory: sessionmaker[Session], username: str, password: str) -> None:
    """Create (or reset) an admin; for throwaway demo and test databases only."""
    password_hash = hash_password(password)
    with session_factory() as session, session.begin():
        user = session.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, password_hash=password_hash)
            session.add(user)
        user.password_hash = password_hash
        user.is_active = True
        user.is_admin = True


def create_app(
    database_url: str | None = None,
    *,
    bootstrap_admin: tuple[str, str] | None = None,
) -> FastAPI:
    """Build the example app.

    ``bootstrap_admin`` (username, password) creates or resets that admin at
    startup; it exists for throwaway databases (see ``__main__``). Real
    deployments use ``faststudio createadmin``.
    """
    engine = build_engine(
        database_url or os.environ.get("FASTSTUDIO_EXAMPLE_DATABASE_URL", DEFAULT_DATABASE_URL)
    )
    session_factory = sessionmaker(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            # Plain sync calls: they run once, before the app serves requests.
            Base.metadata.create_all(engine)
            _seed(session_factory)
            if bootstrap_admin is not None:
                _create_admin(session_factory, *bootstrap_admin)
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="FastStudio sync engine example", lifespan=lifespan)
    app.state.engine = engine
    app.state.session_factory = session_factory

    @app.get("/", include_in_schema=False)
    async def home() -> RedirectResponse:
        return RedirectResponse("/admin/")

    # The application's own endpoint: a `def` route, which FastAPI runs in its
    # thread pool, on the same engine and pool as the admin. It is public in
    # this example (titles only). FastStudio's sign-in does not cover your
    # app's routes: protect them with your own authentication.
    @app.get("/api/books")
    def list_books(session: SessionDep) -> list[BookOut]:
        on_loan = (
            select(Loan.id).where(Loan.book_id == Book.id, Loan.returned_on.is_(None)).exists()
        )
        rows = session.execute(
            select(Book.id, Book.title, Author.name, on_loan).join(Book.author).order_by(Book.id)
        )
        return [
            BookOut(id=id_, title=title, author=author, on_loan=loaned)
            for id_, title, author, loaned in rows
        ]

    # The sync engine itself; `session_maker=session_factory` works too.
    # secret_key comes from FASTSTUDIO_SECRET_KEY.
    admin = Admin(app, engine=engine, auth_backend=ModelUserBackend(User))
    for model_admin in (AuthorAdmin, BookAdmin, LoanAdmin):
        admin.register(model_admin)
    return app
