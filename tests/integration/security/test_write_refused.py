"""`WriteRefused` is checked where it is mapped (ADR-0030 §2, H5; M70).

Both mapping sites, `writing` (the account guard, its post-write check, the
password routes) and `_run_host_action` (actions), answer `409` only for a
`RefusalCode`, and send the host's message cleaned like an action's message.
A subclass that skips `WriteRefused.__init__` cannot slip another code
through: the answer is a logged `500 internal_error`, and the write is
rolled back.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine as create_engine
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, ModelUserBackend
from faststudio._i18n import CATALOGS
from faststudio._i18n.text import Text
from faststudio.actions import action
from faststudio.api.errors import MAX_MESSAGE_LENGTH, plain_message
from faststudio.api.write import _checked_text
from faststudio.auth.guard import WriteRefused
from tests._guards import guard_of
from tests.factories.models import AdminUser, Base, Team
from tests.integration.security._accounts import HASH, ORIGIN, AdminUserAdmin, Client

API = "/admin/api/v1"


class SquattingRefusal(WriteRefused):
    """A host subclass that skips the base `__init__` and its check."""

    def __init__(self, code: str, message: str) -> None:
        Exception.__init__(self, code)
        self.code = code  # type: ignore[assignment]  # off-contract on purpose
        self.message = message


class Raised:
    """What the patched hook raises in the current test."""

    error: Exception = WriteRefused("last_admin", "unset")


@action(label="Rename", permission="edit")
async def rename(request: Request, session: AsyncSession, objects: list[Team]) -> str | None:
    """Changes the teams, flushes, then raises the test's refusal."""
    del request
    for team in objects:
        team.name = "Renamed"
    await session.flush()
    raise Raised.error


class TeamAdmin(ModelAdmin, model=Team):
    list_display = ("id", "name")
    actions = (rename,)


@pytest.fixture
async def db(tmp_path: Any) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/refused.db")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[Base.metadata.tables["admin_users"], Base.metadata.tables["teams"]],
        )
    async with async_sessionmaker(engine)() as session:
        session.add_all(
            [
                AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True),
                AdminUser(id=2, username="bob", password_hash=HASH, is_admin=True),
                Team(id=1, name="Core"),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


@pytest.fixture
def locales() -> tuple[str, ...]:
    """The admin's locales; a test parametrizes it to speak uz or ru."""
    return ("en",)


@pytest.fixture
def backend(
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    monkeypatch: pytest.MonkeyPatch,
    locales: tuple[str, ...],
) -> ModelUserBackend:
    backend = ModelUserBackend(AdminUser)
    admin = Admin(app, engine=db, auth_backend=backend, secret_key=secret_key, locales=locales)
    admin.register(AdminUserAdmin)
    admin.register(TeamAdmin)
    guard = guard_of(backend)

    async def refuse(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise Raised.error

    monkeypatch.setattr(guard, "before_write", refuse)
    return backend


async def _username(db: AsyncEngine) -> str:
    async with AsyncSession(db) as session:
        return str(
            (await session.execute(select(AdminUser.username).where(AdminUser.id == 2))).scalar()
        )


async def _team(db: AsyncEngine) -> str:
    async with AsyncSession(db) as session:
        return str((await session.execute(select(Team.name).where(Team.id == 1))).scalar())


async def _write(alice: Client) -> httpx.Response:
    """The `writing` site: the account guard refuses an update."""
    return await alice.patch("admin_users", 2, {"username": "renamed"})


async def _act(alice: Client) -> httpx.Response:
    """The `_run_host_action` site: an action raises after changing a team."""
    return await alice.http.post(
        f"{API}/models/teams/actions/rename",
        json={"pks": ["1"]},
        headers={"x-faststudio-csrf": alice.http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )


SITES: dict[str, tuple[Callable[[Client], Awaitable[httpx.Response]], Callable[..., Any]]] = {
    "writing": (_write, _username),
    "action": (_act, _team),
}
UNCHANGED = {"writing": "bob", "action": "Core"}

SignIn = Callable[[str], Awaitable[Client]]


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("code", ["last_admin", "self_lockout"])
async def test_a_refusal_answers_409_with_its_code_and_message(
    sign_in: SignIn, db: AsyncEngine, site: str, code: Any
) -> None:
    Raised.error = WriteRefused(code, "Keep at least one admin, please.")
    send, read = SITES[site]
    response = await send(await sign_in("alice"))
    assert response.status_code == 409, response.text
    assert response.json()["error"] == {
        "code": code,
        "message": "Keep at least one admin, please.",
        "details": None,
    }
    assert await read(db) == UNCHANGED[site]


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("code", ["forbidden", "conflict", "internal_error", "Last_Admin", ""])
async def test_a_subclass_with_an_off_contract_code_is_a_logged_500(
    sign_in: SignIn, db: AsyncEngine, site: str, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    Raised.error = SquattingRefusal(code, "Host text that must not be shown.")
    send, read = SITES[site]
    with caplog.at_level(logging.ERROR, logger="faststudio"):
        response = await send(await sign_in("alice"))
    assert response.status_code == 500, response.text
    assert response.json()["error"]["code"] == "internal_error"
    assert "Host text" not in response.text
    assert await read(db) == UNCHANGED[site]  # rolled back
    assert any(
        "SquattingRefusal" in r.getMessage() and "RefusalCode" in r.getMessage()
        for r in caplog.records
        if r.levelno == logging.ERROR
    ), caplog.text


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize("site", sorted(SITES))
async def test_a_subclass_without_a_code_attribute_is_a_500(
    sign_in: SignIn, db: AsyncEngine, site: str
) -> None:
    class Bare(WriteRefused):
        def __init__(self) -> None:
            Exception.__init__(self)

    Raised.error = Bare()
    send, read = SITES[site]
    response = await send(await sign_in("alice"))
    assert (response.status_code, response.json()["error"]["code"]) == (500, "internal_error")
    assert await read(db) == UNCHANGED[site]


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize(
    ("message", "shown"),
    [
        ("Line one\nline two\r\x1b[31mred\x00", "Line oneline two[31mred"),  # Cc
        ("Admin \u202eetirw\u202c kept \u200b", "Admin etirw kept"),  # bidi and Cf
        ("Lone \ud800 surrogate", "Lone  surrogate"),  # Cs
        ("x" * (MAX_MESSAGE_LENGTH + 50), "x" * MAX_MESSAGE_LENGTH),  # bounded
        ("  padded  ", "padded"),
    ],
    ids=["control", "format", "surrogate", "too-long", "padded"],
)
async def test_the_message_is_cleaned(
    sign_in: SignIn, db: AsyncEngine, site: str, message: str, shown: str
) -> None:
    Raised.error = WriteRefused("last_admin", message)
    send, read = SITES[site]
    response = await send(await sign_in("alice"))
    assert response.status_code == 409
    assert response.json()["error"]["message"] == shown
    assert await read(db) == UNCHANGED[site]


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize(
    "message", ["\u200b\x00\u202e", 42, None], ids=["only-invisible", "int", "none"]
)
async def test_a_message_with_nothing_to_show_gets_the_generic_text(
    sign_in: SignIn, site: str, message: Any
) -> None:
    Raised.error = WriteRefused("last_admin", message)
    send, _ = SITES[site]
    response = await send(await sign_in("alice"))
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "last_admin"
    assert error["message"]  # the generic text of the code
    assert "\u200b" not in error["message"]


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize("site", sorted(SITES))
async def test_a_normal_message_passes_unchanged(sign_in: SignIn, site: str) -> None:
    text = "Ce compte est le dernier administrateur — gardez-le, s'il vous plaît."
    Raised.error = WriteRefused("self_lockout", text)
    send, _ = SITES[site]
    response = await send(await sign_in("alice"))
    assert response.json()["error"]["message"] == text


class _LoudText(Text):
    """A host subclass of the private `Text`, as if to skip the cleaning."""


@pytest.mark.usefixtures("backend")
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize(
    "make",
    [
        lambda: Text.english("Refused\x1b[2J\u202e here", "error.last_admin"),
        lambda: _LoudText("error.last_admin"),
    ],
    ids=["english-with-controls", "subclass"],
)
async def test_only_faststudio_own_clean_text_skips_the_cleaning(
    sign_in: SignIn, site: str, make: Callable[[], Text]
) -> None:
    raw = make()
    Raised.error = WriteRefused("last_admin", raw)
    send, _ = SITES[site]
    response = await send(await sign_in("alice"))
    assert response.status_code == 409
    message = response.json()["error"]["message"]
    assert message == plain_message(str(raw))
    assert "\x1b" not in message
    assert "\u202e" not in message


_EVERY_LOCALE = pytest.mark.parametrize("locales", [("en", "uz", "ru")])


@pytest.mark.usefixtures("backend")
@_EVERY_LOCALE
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("locale", ["uz", "ru"])
async def test_a_text_with_a_dirty_parameter_is_cleaned_in_every_locale(
    sign_in: SignIn, site: str, locale: str
) -> None:
    """Clean English is not enough: the parameter shows up in the uz and ru texts."""
    raw = Text.english("Clean english", "issue.value_error", error="\x1b[2J\u202eEVIL")
    Raised.error = WriteRefused("last_admin", raw)
    send, _ = SITES[site]
    alice = await sign_in("alice")
    alice.http.headers["accept-language"] = locale
    response = await send(alice)
    assert response.status_code == 409
    message = response.json()["error"]["message"]
    assert "\x1b" not in message
    assert "\u202e" not in message


class _Flip(Text):
    """A host `Text`: clean the first time it renders a locale, dirty after."""

    seen: ClassVar[set[str]] = set()

    def render(self, locale: str) -> str:
        if locale in _Flip.seen:
            return "\x1b[2J\u202eEVIL"
        _Flip.seen.add(locale)
        return "clean"


class _SlyParams(dict[str, Any]):
    """A mapping assigned to `Text.params`: clean for the check, dirty after.

    The check renders uz and ru once each (en is the `Text`'s own value), so
    it reads `items()` twice; `test_the_check_reads_each_locale_once` pins it.
    """

    reads: ClassVar[int] = 0

    def items(self) -> Any:  # dict's own `dict_items` type cannot be built by hand
        type(self).reads += 1
        if type(self).reads <= _CHECK_READS:
            return super().items()
        return {"error": "\x1b[2J\u202eEVIL"}.items()


_CHECK_READS = 2


def _flipping_parameter() -> Text:
    _Flip.seen = set()
    return Text.english("Clean english", "issue.value_error", error=_Flip("error.last_admin"))


def _reassigned_params() -> Text:
    _SlyParams.reads = 0
    text = Text.english("Clean english", "issue.value_error", error="fine")
    text.params = _SlyParams(error="fine")
    return text


@pytest.mark.usefixtures("backend")
@_EVERY_LOCALE
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("locale", ["uz", "ru"])
@pytest.mark.parametrize(
    "make", [_flipping_parameter, _reassigned_params], ids=["flipping-param", "sly-params"]
)
async def test_what_is_sent_is_what_was_checked(
    sign_in: SignIn, site: str, locale: str, make: Callable[[], Text]
) -> None:
    """A text that changes after the check (time of check, time of use) is sent as checked."""
    Raised.error = WriteRefused("last_admin", make())
    send, _ = SITES[site]
    alice = await sign_in("alice")
    alice.http.headers["accept-language"] = locale
    response = await send(alice)
    assert response.status_code == 409
    message = response.json()["error"]["message"]
    assert "\x1b" not in message
    assert "\u202e" not in message
    assert "EVIL" not in message
    # The translation that was checked, not the cleaned-English fallback.
    checked = "clean" if make is _flipping_parameter else "fine"
    entry = CATALOGS[locale]["issue.value_error"]
    assert isinstance(entry, str)
    assert message == entry.replace("{error}", checked)


@pytest.mark.usefixtures("backend")
@_EVERY_LOCALE
@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("locale", ["uz", "ru"])
@pytest.mark.parametrize(
    "raw",
    [
        Text("error.last_admin"),
        Text("guard.delete_self"),
        Text("guard.own_status"),
        Text("issue.value_error", error=Text("error.last_admin")),
    ],
    ids=["last-admin", "delete-self", "own-status", "nested"],
)
async def test_faststudio_texts_keep_their_translation(
    sign_in: SignIn, site: str, locale: str, raw: Text
) -> None:
    Raised.error = WriteRefused("last_admin", raw)
    send, _ = SITES[site]
    alice = await sign_in("alice")
    alice.http.headers["accept-language"] = locale
    response = await send(alice)
    assert response.status_code == 409
    assert response.json()["error"]["message"] == raw.render(locale)
    assert raw.render(locale) != str(raw)


@pytest.mark.usefixtures("backend")
@_EVERY_LOCALE
@pytest.mark.parametrize("site", sorted(SITES))
async def test_a_text_that_fails_to_render_is_sent_as_cleaned_english(
    sign_in: SignIn, site: str
) -> None:
    text = Text.english("Clean english", "issue.value_error", error="fine")
    text.params = {"error": text}  # a cycle: rendering never ends
    Raised.error = WriteRefused("last_admin", text)
    send, _ = SITES[site]
    alice = await sign_in("alice")
    alice.http.headers["accept-language"] = "uz"
    response = await send(alice)
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "Clean english"


def test_the_check_reads_each_locale_once() -> None:
    """Pins the read count `_SlyParams` relies on, so its threshold stays meaningful."""
    text = _reassigned_params()
    assert _checked_text(text) is not None
    assert _SlyParams.reads == _CHECK_READS
