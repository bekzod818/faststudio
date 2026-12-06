"""Field adapters, the opt-in `time` type and widget hints (ADR-0019, M30)."""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import AsyncIterator, Callable
from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Enum, ForeignKey, Integer, String, Time, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import TypeDecorator

from faststudio import Admin, ConfigurationError, ModelAdmin, ModelUserBackend, hash_password
from faststudio.fields import TIME, FieldAdapter

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"


class Sealed(TypeDecorator[str]):
    """A stand-in for an encrypted string: stored reversed with a marker."""

    impl = String(200)
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: object) -> str | None:
        return None if value is None else "sealed:" + value[::-1]

    def process_result_value(self, value: str | None, dialect: object) -> str | None:
        return None if value is None else value.removeprefix("sealed:")[::-1]


class Cents(TypeDecorator[int]):
    """Money stored as integer cents."""

    impl = Integer
    cache_ok = True


class YesNo(TypeDecorator[str]):
    """A flag stored as "Y" or "N"."""

    impl = String(1)
    cache_ok = True


class Mood(enum.Enum):
    HAPPY = "happy"
    SAD = "sad"


class _Base(DeclarativeBase):
    pass


class Staff(_Base):
    __tablename__ = "fa_staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=True)


class Shelf(_Base):
    __tablename__ = "fa_shelves"

    code: Mapped[str] = mapped_column(String(20), primary_key=True)  # a string key


class Item(_Base):
    __tablename__ = "fa_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    secret: Mapped[str | None] = mapped_column(Sealed)
    price: Mapped[int | None] = mapped_column(Cents)
    opens: Mapped[time | None] = mapped_column(Time)
    zoned: Mapped[time | None] = mapped_column(Time(timezone=True))
    mood: Mapped[str | None] = mapped_column(String(10))
    site: Mapped[str | None] = mapped_column(String(200))
    shelf_code: Mapped[str | None] = mapped_column(ForeignKey("fa_shelves.code"))
    kind: Mapped[Mood | None] = mapped_column(Enum(Mood))
    flag: Mapped[str | None] = mapped_column(YesNo)


def _unseal_wire(value: str) -> str:
    return value


SEALED = FieldAdapter(
    match=Sealed, field_type="string", to_python=str.strip, to_wire=_unseal_wire, max_length=50
)


def _cents(value: Decimal) -> int:
    if value.as_tuple().exponent < -2:  # type: ignore[operator]  # finite decimals
        msg = "at most 2 decimal places"
        raise ValueError(msg)
    return int(value * 100)


MONEY = FieldAdapter(
    match=Cents,
    field_type="decimal",
    to_python=_cents,
    to_wire=lambda cents: str(Decimal(cents) / 100),
    supports=frozenset({"order"}),
)
MOODS = FieldAdapter(
    match=String,  # broad: string keys and FKs must keep their built-in mapping
    field_type="enum",
    to_python=lambda value: value,
    to_wire=lambda value: value,
    choices=(("happy", "Happy"), ("sad", "Sad")),
    supports=frozenset({"filter"}),
    accepts=lambda column_type: getattr(column_type, "length", None) == 10,
)


class ItemAdmin(ModelAdmin, model=Item):
    identity = "items"
    list_display = ("id", "secret", "price", "mood")
    list_filter = ("mood",)
    widgets = {"site": "url"}  # noqa: RUF012 - a ModelAdmin option


class ShelfAdmin(ModelAdmin, model=Shelf):
    identity = "shelves"


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
    async with AsyncSession(engine) as session:
        session.add(Staff(id=1, username="admin", password_hash=hash_password(PASSWORD)))
        session.add(Shelf(code="A1"))
        await session.commit()
    yield engine
    await engine.dispose()


Mount = Callable[..., Admin]


@pytest.fixture
def mount(
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Mount:
    def build(*admins: type[ModelAdmin], adapters: Any = (SEALED, MONEY, MOODS, TIME)) -> Admin:
        monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
        admin = Admin(
            app,
            engine=engine,
            auth_backend=ModelUserBackend(Staff),
            secret_key=secret_key,
            field_adapters=adapters,
        )
        for model_admin in admins or (ItemAdmin, ShelfAdmin):
            admin.register(model_admin)
        return admin

    return build


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        yield http


async def _sign_in(http: httpx.AsyncClient) -> dict[str, str]:
    await http.get(f"{API}/auth/me")
    headers = {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}
    response = await http.post(
        f"{API}/auth/login", json={"username": "admin", "password": PASSWORD}, headers=headers
    )
    assert response.status_code == 200, response.text
    return {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}


def _fields(meta: dict[str, Any], identity: str) -> dict[str, dict[str, Any]]:
    model = next(m for m in meta["models"] if m["identity"] == identity)
    return {f["name"]: f for f in model["fields"]}


# --------------------------------------------------------------------------- mapping


async def test_adapted_fields_round_trip(
    mount: Mount, api: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    mount()
    headers = await _sign_in(api)
    fields = _fields((await api.get(f"{API}/meta")).json(), "items")
    assert {n: (f["type"], f["readonly"]) for n, f in fields.items() if n != "id"} == {
        "secret": ("string", False),
        "price": ("decimal", False),
        "opens": ("time", False),
        "zoned": ("unsupported", True),  # TIME's accepts refuses timezone-aware columns
        "mood": ("enum", False),
        "site": ("string", False),  # String(200): MOODS' accepts refuses it
        "shelf_code": ("foreign_key", False),  # a key column: never adapted
        "kind": ("enum", False),
        "flag": ("string", False),  # YesNo converts nothing: its base type
    }
    assert fields["secret"]["max_length"] == 50
    assert [c["value"] for c in fields["mood"]["choices"]] == ["happy", "sad"]
    assert fields["site"]["widget"] == "url"
    assert fields["secret"]["widget"] is None
    shelf = _fields((await api.get(f"{API}/meta")).json(), "shelves")["code"]
    assert shelf["type"] == "string"  # a string primary key keeps the built-in mapping

    body = {
        "secret": "  hunter2 ",
        "price": "12.34",
        "opens": "09:30:00",
        "mood": "happy",
        "shelf_code": "A1",
        "kind": "SAD",
    }
    created = await api.post(f"{API}/models/items/items", json=body, headers=headers)
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    assert (data["secret"], data["price"], data["opens"], data["mood"]) == (
        "hunter2",
        "12.34",
        "09:30:00",
        "happy",
    )
    async with AsyncSession(engine) as session:
        row = await session.scalar(select(Item))
        assert row is not None
        assert (row.price, row.opens, row.kind) == (1234, time(9, 30), Mood.SAD)
    pk = created.json()["pk"]
    updated = await api.patch(
        f"{API}/models/items/items/{pk}", json={"price": "0.5", "opens": None}, headers=headers
    )
    assert updated.status_code == 200, updated.text
    assert (updated.json()["data"]["price"], updated.json()["data"]["opens"]) == ("0.5", None)


async def test_time_stays_read_only_without_the_adapter(
    mount: Mount, api: httpx.AsyncClient
) -> None:
    mount(adapters=(SEALED, MOODS))
    headers = await _sign_in(api)
    fields = _fields((await api.get(f"{API}/meta")).json(), "items")
    assert (fields["opens"]["type"], fields["opens"]["readonly"]) == ("unsupported", True)
    refused = await api.post(f"{API}/models/items/items", json={"opens": "09:00"}, headers=headers)
    assert refused.status_code == 422


async def test_times_with_a_timezone_are_refused(mount: Mount, api: httpx.AsyncClient) -> None:
    mount()
    headers = await _sign_in(api)
    for value in ("09:30:00+02:00", "25:00", 930, "9h30"):
        response = await api.post(
            f"{API}/models/items/items", json={"opens": value}, headers=headers
        )
        assert response.status_code == 422, value


# --------------------------------------------------------------------------- errors


async def test_to_python_refusals_are_422_without_the_value(
    mount: Mount, api: httpx.AsyncClient
) -> None:
    mount()
    headers = await _sign_in(api)
    response = await api.post(f"{API}/models/items/items", json={"price": "1.234"}, headers=headers)
    assert response.status_code == 422
    issue = response.json()["error"]["details"][0]
    assert issue["loc"] == ["price"]
    assert "1.234" not in response.text


@pytest.mark.parametrize(("error", "status"), [(TypeError, 422), (RuntimeError, 500)])
async def test_other_to_python_errors(
    mount: Mount,
    api: httpx.AsyncClient,
    error: type[Exception],
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(value: str) -> str:
        raise error("secret value " + value)

    adapter = FieldAdapter(match=Sealed, field_type="string", to_python=broken, to_wire=str)
    mount(adapters=(adapter, MOODS))
    headers = await _sign_in(api)
    response = await api.post(f"{API}/models/items/items", json={"secret": "xyz"}, headers=headers)
    assert response.status_code == status
    assert "xyz" not in response.text
    assert "xyz" not in caplog.text
    if status == 500:
        assert "to_python failed on fa_items.secret: RuntimeError" in caplog.text


@pytest.mark.parametrize("to_wire", [lambda v: 1 / 0, lambda v: object()])
async def test_to_wire_failures_are_500_without_the_value(
    mount: Mount,
    api: httpx.AsyncClient,
    engine: AsyncEngine,
    to_wire: Callable[[Any], Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with AsyncSession(engine) as session:
        session.add(Item(id=1, secret="classified"))
        await session.commit()
    adapter = FieldAdapter(match=Sealed, field_type="string", to_python=str, to_wire=to_wire)
    mount(adapters=(adapter, MOODS))
    await _sign_in(api)
    response = await api.get(f"{API}/models/items/items/1")
    assert response.status_code == 500
    assert "classified" not in response.text
    assert "classified" not in caplog.text


# --------------------------------------------------------------------------- filters and sorting


async def test_filters_convert_like_writes_and_sorting_needs_support(
    mount: Mount, api: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    async with AsyncSession(engine) as session:
        session.add_all([Item(id=1, mood="happy"), Item(id=2, mood="sad")])
        await session.commit()
    admin = mount()
    await _sign_in(api)
    response = await api.get(f"{API}/models/items/items", params={"filter[mood]": "sad"})
    assert [row["pk"] for row in response.json()["items"]] == ["2"]
    bad = await api.get(f"{API}/models/items/items", params={"filter[mood]": "angry"})
    assert bad.status_code == 400
    sortable = admin._registry.get("items").sortable_fields
    assert "price" in sortable  # MONEY supports order
    assert "secret" not in sortable  # SEALED does not


def _admin_class(**options: Any) -> type[ModelAdmin]:
    return type("BadItemAdmin", (ModelAdmin,), {"identity": "bad", **options}, model=Item)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"search_fields": ("secret",)}, "does not support search"),
        ({"list_filter": ("price",)}, "does not support filters"),
        ({"ordering": ("secret",)}, "does not support ordering"),
        ({"widgets": {"price": "url"}}, "needs a field of type string"),
        ({"widgets": {"site": "rainbow"}}, "is not one of"),
        ({"widgets": {"missing": "url"}}, "is not a visible column field"),
        ({"widgets": "url"}, "must be a mapping"),
    ],
)
def test_registration_refusals(mount: Mount, options: dict[str, Any], message: str) -> None:
    admin = mount(ShelfAdmin)
    with pytest.raises(ConfigurationError, match=message):
        admin.register(_admin_class(**options))


def test_adapters_with_support_may_be_searched_filtered_and_sorted(mount: Mount) -> None:
    searchable = FieldAdapter(
        match=Sealed,
        field_type="string",
        to_python=str,
        to_wire=str,
        supports=frozenset({"search", "order"}),
    )
    admin = mount(ShelfAdmin, adapters=(searchable, MONEY, MOODS))
    admin.register(
        _admin_class(
            search_fields=("secret",), ordering=("price", "-secret"), list_filter=("mood",)
        )
    )
    assert admin._registry.get("bad").search_fields == ("secret",)


# --------------------------------------------------------------------------- configuration


def test_matching_prefers_the_most_specific_adapter(mount: Mount) -> None:
    general = FieldAdapter(match=TypeDecorator, field_type="string", to_python=str, to_wire=str)
    admin = mount(adapters=(general, SEALED, MOODS))
    specs = admin._registry.get("items").field_specs
    assert specs["secret"].adapter is SEALED  # Sealed is nearer than TypeDecorator
    assert specs["price"].adapter is general  # Cents: only the general one matches


def test_two_adapters_for_one_type_are_refused(mount: Mount) -> None:
    other = FieldAdapter(match=Sealed, field_type="text", to_python=str, to_wire=str)
    with pytest.raises(ConfigurationError, match="two adapters match Sealed"):
        mount(adapters=(SEALED, other))
    bad: list[Any] = ["x", [object()]]
    for adapters in bad:
        with pytest.raises(ConfigurationError, match="field_adapters"):
            mount(adapters=adapters)


YESNO = FieldAdapter(
    match=YesNo,
    field_type="boolean",
    to_python=lambda flag: "Y" if flag else "N",
    to_wire=lambda stored: stored == "Y",
    supports=frozenset({"filter"}),
)


def _picky(value: str) -> str:
    if value == "sad":
        msg = "not today"
        raise ValueError(msg)
    return value


async def test_adapted_boolean_filters_and_refused_filter_values(
    mount: Mount, api: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    async with AsyncSession(engine) as session:
        session.add_all([Item(id=1, flag="Y", mood="happy"), Item(id=2, flag="N", mood="sad")])
        await session.commit()
    picky = FieldAdapter(
        match=String,
        field_type="enum",
        to_python=_picky,
        to_wire=lambda value: value,
        choices=(("happy", "Happy"), ("sad", "Sad")),
        supports=frozenset({"filter"}),
        accepts=lambda column_type: getattr(column_type, "length", None) == 10,
    )

    class FlagAdmin(ModelAdmin, model=Item):
        identity = "flags"
        list_display = ("id", "flag", "mood")
        list_filter = ("flag", "mood")

    mount(FlagAdmin, adapters=(YESNO, picky))
    await _sign_in(api)
    response = await api.get(f"{API}/models/flags/items", params={"filter[flag]": "true"})
    assert [row["pk"] for row in response.json()["items"]] == ["1"]
    assert response.json()["items"][0]["data"]["flag"] is True
    refused = await api.get(f"{API}/models/flags/items", params={"filter[mood]": "sad"})
    assert refused.status_code == 400
    unknown = await api.get(f"{API}/models/flags/items", params={"filter[flag]": "maybe"})
    assert unknown.status_code == 400


# --------------------------------------------------------------------------- review fixes


class Board(_Base):
    """A key the mapper declares; the table does not flag it (e.g. a view)."""

    __tablename__ = "fa_boards"
    __mapper_args__ = {"primary_key": ["code"]}  # noqa: RUF012

    code: Mapped[str] = mapped_column(String(10))
    title: Mapped[str | None] = mapped_column(String(10))


def test_a_key_declared_on_the_mapper_is_never_adapted(mount: Mount) -> None:
    class BoardAdmin(ModelAdmin, model=Board):
        identity = "boards"

    broad = FieldAdapter(match=String, field_type="string", to_python=str, to_wire=str)
    admin = mount(BoardAdmin, adapters=(broad,))
    specs = admin._registry.get("boards").field_specs
    assert specs["code"].adapter is None
    assert specs["title"].adapter is broad
    assert specs["title"].max_length == 10  # the column's own length still applies


@pytest.mark.parametrize(
    ("field_type", "wire", "extra"),
    [
        ("integer", {"evil": [1]}, {}),
        ("integer", True, {}),
        ("boolean", "javascript:alert(1)", {}),
        ("string", 5, {}),
        ("float", "1.5", {}),
        ("enum", "angry", {"choices": (("happy", "Happy"),)}),
    ],
)
async def test_to_wire_must_fit_the_field_type(  # noqa: PLR0917 - fixtures
    mount: Mount,
    api: httpx.AsyncClient,
    engine: AsyncEngine,
    field_type: str,
    wire: object,
    extra: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with AsyncSession(engine) as session:
        session.add(Item(id=1, secret="classified"))
        await session.commit()
    adapter = FieldAdapter(
        match=Sealed,
        field_type=field_type,  # type: ignore[arg-type]
        to_python=str,
        to_wire=lambda value: wire,
        **extra,
    )
    mount(adapters=(adapter, MOODS))
    await _sign_in(api)
    response = await api.get(f"{API}/models/items/items/1")
    assert response.status_code == 500
    assert "classified" not in caplog.text
    assert "javascript" not in caplog.text


async def test_filter_adapter_failures_are_500_without_the_value(
    mount: Mount, api: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    def explode(value: str) -> str:
        raise RuntimeError("leak " + value)

    broken = FieldAdapter(
        match=String,
        field_type="enum",
        to_python=explode,
        to_wire=lambda value: value,
        choices=(("happy", "Happy"), ("sad", "Sad")),
        supports=frozenset({"filter"}),
        accepts=lambda column_type: getattr(column_type, "length", None) == 10,
    )
    mount(adapters=(broken,))
    await _sign_in(api)
    response = await api.get(f"{API}/models/items/items", params={"filter[mood]": "sad"})
    assert response.status_code == 500
    assert "leak" not in caplog.text
    assert "to_python failed on a filter of fa_items.mood: RuntimeError" in caplog.text


async def test_times_must_use_the_iso_wire_form(mount: Mount, api: httpx.AsyncClient) -> None:
    mount()
    headers = await _sign_in(api)
    for value in ("09:30:00,5", "09:30:00.1234567", "09:30:5"):
        response = await api.post(
            f"{API}/models/items/items", json={"opens": value}, headers=headers
        )
        assert response.status_code == 422, value
    ok = await api.post(f"{API}/models/items/items", json={"opens": "09:30:00.5"}, headers=headers)
    assert ok.status_code == 201
    assert ok.json()["data"]["opens"] == "09:30:00.500000"


def test_widget_values_must_be_names(mount: Mount) -> None:
    admin = mount(ShelfAdmin)
    with pytest.raises(ConfigurationError, match="is not one of"):
        admin.register(_admin_class(widgets={"site": ["url"]}))


BROAD = FieldAdapter(match=String, field_type="string", to_python=str, to_wire=str)


def test_a_broad_adapter_never_takes_key_columns(mount: Mount) -> None:
    """No `accepts`: only the key guard keeps the PK and FK on their built-in mapping."""

    class LooseItemAdmin(ModelAdmin, model=Item):
        identity = "loose"

    admin = mount(ShelfAdmin, LooseItemAdmin, adapters=(BROAD,))
    shelf = admin._registry.get("shelves").field_specs["code"]
    item = admin._registry.get("loose").field_specs
    assert (shelf.type, shelf.adapter) == ("string", None)
    assert (item["shelf_code"].type, item["shelf_code"].adapter) == ("foreign_key", None)
    assert item["site"].adapter is BROAD
    # Enum subclasses String in SQLAlchemy: a broad adapter takes enums too unless
    # its `accepts` excludes them (documented in configuration.md).
    assert item["kind"].adapter is BROAD


def test_adapted_fields_are_never_record_labels(mount: Mount) -> None:
    from faststudio.registry import label_field  # noqa: PLC0415

    admin = mount()
    registered = admin._registry.get("items")
    assert registered.field_specs["secret"].adapter is SEALED
    assert label_field(registered) != "secret"


async def test_search_compares_stored_values_without_converting_the_pattern(
    mount: Mount, api: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    async with AsyncSession(engine) as session:
        session.add(Item(id=1, secret="abc"))  # stored as "sealed:cba"
        await session.commit()
    searchable = FieldAdapter(
        match=Sealed,
        field_type="string",
        to_python=str,
        to_wire=str,
        supports=frozenset({"search"}),
    )

    class SearchAdmin(ModelAdmin, model=Item):
        identity = "searchable"
        search_fields = ("secret",)

    mount(SearchAdmin, adapters=(searchable,))
    await _sign_in(api)
    stored = await api.get(f"{API}/models/searchable/items", params={"q": "sealed:cb"})
    assert [row["pk"] for row in stored.json()["items"]] == ["1"]
    plain = await api.get(f"{API}/models/searchable/items", params={"q": "abc"})
    assert plain.json()["items"] == []  # the pattern is never run through the decorator


async def test_a_failing_to_wire_on_a_redacted_field_never_breaks_the_write(
    mount: Mount, api: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    from faststudio.audit import AuditEvent  # noqa: PLC0415

    events: list[AuditEvent] = []

    class Sink:
        async def record(self, session: AsyncSession, event: AuditEvent) -> None:
            del session
            events.append(event)

    def no_wire(value: str) -> str:
        raise RuntimeError

    hidden = FieldAdapter(match=Sealed, field_type="string", to_python=str, to_wire=no_wire)

    class RedactedAdmin(ModelAdmin, model=Item):
        identity = "redacted"
        list_display = ("id", "price")
        exclude = ("secret",)
        audit_redact = ("price",)

    async with AsyncSession(engine) as session:
        session.add(Item(id=1, price=100))
        await session.commit()
    admin = mount(RedactedAdmin, adapters=(hidden, MONEY))
    admin._sub_app.state.faststudio = dataclasses.replace(
        admin._sub_app.state.faststudio, audit_log=Sink()
    )
    headers = await _sign_in(api)
    response = await api.patch(
        f"{API}/models/redacted/items/1", json={"price": "2.00"}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert events[-1].changes == {"price": ["[redacted]", "[redacted]"]}


def test_every_widget_registers_on_its_types(mount: Mount) -> None:
    admin = mount(ShelfAdmin, adapters=(MOODS,))
    admin.register(
        _admin_class(widgets={"site": "textarea", "mood": "radio", "kind": "radio", "flag": "tel"})
    )
    specs = admin._registry.get("bad").field_specs
    assert (specs["site"].widget, specs["mood"].widget, specs["kind"].widget) == (
        "textarea",
        "radio",
        "radio",
    )


class Box:
    """A stored value object with the default, identity-based repr."""

    def __init__(self, cents: int) -> None:
        self.cents = cents


class Boxed(TypeDecorator[Box]):
    impl = Integer
    cache_ok = True

    def process_bind_param(self, value: Box | None, dialect: object) -> int | None:
        return None if value is None else value.cents

    def process_result_value(self, value: int | None, dialect: object) -> Box | None:
        return None if value is None else Box(value)


class Wallet(_Base):
    __tablename__ = "fa_wallets"

    id: Mapped[int] = mapped_column(primary_key=True)
    balance: Mapped[Box | None] = mapped_column(Boxed)
    note: Mapped[str | None] = mapped_column(String(20))


BOXED = FieldAdapter(match=Boxed, field_type="integer", to_python=Box, to_wire=lambda b: b.cents)


class WalletAdmin(ModelAdmin, model=Wallet):
    identity = "wallets"
    audit_redact = ("balance",)


def test_redacted_value_objects_fingerprint_by_value_not_identity(mount: Mount) -> None:
    """Two loads of the same stored value compare equal: no phantom audit changes."""
    from faststudio.api._audit import _snapshot_sync  # noqa: PLC0415

    registered = mount(WalletAdmin, adapters=(BOXED,))._registry.get("wallets")
    redact = frozenset({"balance"})
    first = _snapshot_sync(registered, redact, Wallet(id=1, balance=Box(5), note="a"))
    again = _snapshot_sync(registered, redact, Wallet(id=1, balance=Box(5), note="a"))
    other = _snapshot_sync(registered, redact, Wallet(id=1, balance=Box(6), note="a"))
    assert first == again  # separate Box objects with the same cents
    assert first != other


def test_a_failing_to_wire_falls_back_to_repr_silently(
    mount: Mount, caplog: pytest.LogCaptureFixture
) -> None:
    from faststudio.api._audit import _fingerprint  # noqa: PLC0415

    def no_wire(value: object) -> object:
        raise RuntimeError("secret " + repr(value))

    failing = FieldAdapter(match=Boxed, field_type="integer", to_python=Box, to_wire=no_wire)
    spec = mount(WalletAdmin, adapters=(failing,))._registry.get("wallets").field_specs["balance"]
    assert _fingerprint(spec, "x") == repr("x")
    assert _fingerprint(spec, None) is None
    assert "secret" not in caplog.text


def test_accepts_errors_name_the_admin_class(mount: Mount) -> None:
    def broken(column_type: object) -> bool:
        raise RuntimeError

    exploding = FieldAdapter(
        match=Sealed, field_type="string", to_python=str, to_wire=str, accepts=broken
    )
    with pytest.raises(ConfigurationError, match=r"^ItemAdmin: FieldAdapter.accepts failed"):
        mount(adapters=(exploding, MOODS))
