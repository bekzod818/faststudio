"""Relation and range filter parameters (M79, ADR-0032 §2).

The property tests draw their inputs from a seeded `random.Random`, so a
failure is reproducible: the seed and the input are in the test id or the
assertion message.
"""

from __future__ import annotations

import random
import re
import string
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from faststudio import Admin, ModelAdmin
from faststudio.api.errors import ApiError
from faststudio.query._params import (
    MAX_FILTER_DATETIME_LENGTH,
    MAX_FILTER_NUMBER_LENGTH,
    Bounds,
    parse_export_params,
    parse_list_params,
)
from faststudio.registry import RegisteredModel
from tests._stubs import StubAuthBackend
from tests.factories.filter_models import Code, Sale, Shop

CAP = 10_000
RANGES = ("day", "at_naive", "at_aware", "qty", "small", "big", "price", "ratio")
RELATIONS = ("shop_id", "home_shop_id", "code", "lot")


class ShopAdmin(ModelAdmin, model=Shop):
    identity = "shops"
    list_display = ("id", "name")


class CodeAdmin(ModelAdmin, model=Code):
    identity = "codes"
    list_display = ("code", "title")


class SaleAdmin(ModelAdmin, model=Sale):
    identity = "sales"
    list_display = ("id", "shop_id", "day", "qty")
    list_filter = (*RELATIONS, *RANGES, "paid")


@pytest.fixture
def sales(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> RegisteredModel:
    admin = Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)
    for admin_class in (ShopAdmin, CodeAdmin, SaleAdmin):
        admin.register(admin_class)
    return admin._registry.get("sales")


def parse(sales: RegisteredModel, *items: tuple[str, str]) -> dict[str, object]:
    return dict(parse_list_params(list(items), sales, 100, max_list_offset=CAP).filters)


def _outcome(sales: RegisteredModel, *items: tuple[str, str]) -> dict[str, object] | ApiError:
    """The parsed filters, or the refusal (for the property tests)."""
    try:
        return parse(sales, *items)
    except ApiError as exc:
        return exc


def refused(sales: RegisteredModel, *items: tuple[str, str]) -> ApiError:
    with pytest.raises(ApiError) as exc_info:
        parse_list_params(list(items), sales, 100, max_list_offset=CAP)
    error = exc_info.value
    assert (error.status_code, error.code) == (400, "invalid_query")
    for _key, value in items:  # messages never echo a submitted value
        if len(value) > 3:
            assert value not in error.message
    return error


# --------------------------------------------------------------------------- keys


@pytest.mark.parametrize(
    "key",
    [
        "filter[qty][gt]",
        "filter[qty][GTE]",
        "filter[qty][gte][lte]",
        "filter[qty]][gte]",
        "filter[[qty]][gte]",
        "filter[qty][]",
        "filter[]",
        "filter[][gte]",
        "filter[qty] [gte]",
        "filter[qty][gte] ",
        "filter[qty][gte]x",
        "Filter[qty][gte]",
    ],
)
def test_malformed_keys_are_unknown_parameters(sales: RegisteredModel, key: str) -> None:
    error = refused(sales, (key, "1"))
    assert error.message == "Unknown query parameter."


def test_the_old_greedy_key_no_longer_reads_a_bracketed_name(sales: RegisteredModel) -> None:
    # 1.0's `filter\[(.+)\]` read "qty][gte" as one name; the strict pattern reads a bound.
    assert parse(sales, ("filter[qty][gte]", "1")) == {"qty": Bounds(gte=1)}


def test_unknown_filter_names_are_refused(sales: RegisteredModel) -> None:
    assert refused(sales, ("filter[note][gte]", "1")).message == "Unknown filter."
    assert refused(sales, ("filter[nope]", "1")).message == "Unknown filter."


def test_a_bound_given_twice_is_refused(sales: RegisteredModel) -> None:
    error = refused(sales, ("filter[qty][gte]", "1"), ("filter[qty][gte]", "2"))
    assert error.message == "Query parameters must not be repeated."


@pytest.mark.parametrize("field", RANGES)
def test_range_kinds_need_a_bound(sales: RegisteredModel, field: str) -> None:
    error = refused(sales, (f"filter[{field}]", "1"))
    assert "[gte]" in error.message
    refused(sales, (f"filter[{field}]", "null"))  # no null test on a range either


@pytest.mark.parametrize("field", [*RELATIONS, "paid"])
@pytest.mark.parametrize("bound", ["gte", "lte"])
def test_other_kinds_take_no_bound(sales: RegisteredModel, field: str, bound: str) -> None:
    error = refused(sales, (f"filter[{field}][{bound}]", "1"))
    assert "range" in error.message


def test_both_bounds_and_other_filters_combine(sales: RegisteredModel) -> None:
    filters = parse(
        sales,
        ("filter[qty][gte]", "2"),
        ("filter[qty][lte]", "5"),
        ("filter[price][lte]", "9.99"),
        ("filter[shop_id]", "3"),
        ("filter[paid]", "true"),
    )
    assert filters == {
        "qty": Bounds(gte=2, lte=5),
        "price": Bounds(lte=Decimal("9.99")),
        "shop_id": 3,
        "paid": True,
    }


# --------------------------------------------------------------------------- numbers


@pytest.mark.parametrize(
    ("field", "raw", "expected"),
    [
        ("qty", "0", 0),
        ("qty", "-7", -7),
        ("qty", "007", 7),
        ("qty", str(2**31 - 1), 2**31 - 1),
        ("qty", str(-(2**31)), -(2**31)),
        ("small", str(2**15 - 1), 2**15 - 1),
        ("big", str(2**63 - 1), 2**63 - 1),
        ("big", str(-(2**63)), -(2**63)),
        ("price", "12.50", Decimal("12.50")),
        ("price", "-0.01", Decimal("-0.01")),
        ("price", "1" * 30 + "." + "1" * 9, Decimal("1" * 30 + "." + "1" * 9)),
        ("ratio", "0.1", 0.1),
        ("ratio", "-3", -3.0),
    ],
)
def test_number_bounds_are_converted(
    sales: RegisteredModel, field: str, raw: str, expected: object
) -> None:
    [value] = parse(sales, (f"filter[{field}][gte]", raw)).values()
    assert value == Bounds(gte=expected)
    assert isinstance(value, Bounds)
    assert type(value.gte) is type(expected)


@pytest.mark.parametrize(
    ("field", "raw"),
    [
        ("qty", "1.0"),  # an integer column refuses fractions
        ("qty", "1.5"),
        ("qty", str(2**31)),  # past Integer
        ("qty", str(-(2**31) - 1)),
        ("small", str(2**15)),
        ("big", str(2**63)),
        ("qty", "1e3"),  # no exponent
        ("price", "1E3"),
        ("ratio", "1e308"),
        ("ratio", "inf"),
        ("ratio", "nan"),
        ("price", "NaN"),
        ("price", "Infinity"),
        ("qty", "+1"),
        ("qty", " 1"),
        ("qty", "1 "),
        ("qty", ""),
        ("qty", "-"),
        ("price", ".5"),
        ("price", "5."),
        ("price", "1,5"),
        ("price", "0x10"),
        ("qty", "\u0661"),  # Arabic-Indic digit one
        ("qty", "1_000"),
        ("price", "1" * (MAX_FILTER_NUMBER_LENGTH + 1)),
        ("ratio", "1" * (MAX_FILTER_NUMBER_LENGTH + 1)),
    ],
)
def test_bad_numbers_are_refused(sales: RegisteredModel, field: str, raw: str) -> None:
    refused(sales, (f"filter[{field}][lte]", raw))


def test_numbers_are_capped_at_40_characters(sales: RegisteredModel) -> None:
    assert MAX_FILTER_NUMBER_LENGTH == 40
    longest = "-" + "9" * 30 + "." + "9" * 8  # 40 characters
    assert len(longest) == MAX_FILTER_NUMBER_LENGTH
    assert parse(sales, ("filter[price][gte]", longest)) == {"price": Bounds(gte=Decimal(longest))}


# --------------------------------------------------------------------------- dates


def test_date_bounds(sales: RegisteredModel) -> None:
    filters = parse(sales, ("filter[day][gte]", "2026-02-28"), ("filter[day][lte]", "2026-03-01"))
    assert filters == {"day": Bounds(gte=date(2026, 2, 28), lte=date(2026, 3, 1))}


@pytest.mark.parametrize(
    "raw",
    [
        "2026-02-30",
        "2026-13-01",
        "2026-1-01",
        "20260101",
        "2026-W01-1",
        "2026-001",
        "2026-01-01T00:00",
        "2026-01-01 ",
        "+2026-01-01",
        "\u0662026-01-01",
    ],
)
def test_bad_dates_are_refused(sales: RegisteredModel, raw: str) -> None:
    refused(sales, ("filter[day][gte]", raw))


# --------------------------------------------------------------------------- datetimes

TASHKENT = timezone(timedelta(hours=5))


@pytest.mark.parametrize(
    ("raw", "naive", "aware"),
    [
        (
            "2026-03-01T10:15",
            datetime(2026, 3, 1, 10, 15),
            datetime(2026, 3, 1, 10, 15, tzinfo=UTC),  # no offset: taken as UTC
        ),
        (
            "2026-03-01T10:15:59.999999",
            datetime(2026, 3, 1, 10, 15, 59, 999999),
            datetime(2026, 3, 1, 10, 15, 59, 999999, tzinfo=UTC),
        ),
        ("2026-03-01T10:15:30.5", datetime(2026, 3, 1, 10, 15, 30, 500000), None),
    ],
)
def test_datetimes_without_an_offset(
    sales: RegisteredModel, raw: str, naive: datetime, aware: datetime | None
) -> None:
    assert parse(sales, ("filter[at_naive][gte]", raw)) == {"at_naive": Bounds(gte=naive)}
    [value] = parse(sales, ("filter[at_aware][gte]", raw)).values()
    assert isinstance(value, Bounds)
    assert isinstance(value.gte, datetime)
    assert value.gte.utcoffset() == timedelta(0)
    assert value.gte == (aware or naive.replace(tzinfo=UTC))


@pytest.mark.parametrize(
    ("raw", "utc"),
    [
        ("2026-03-01T10:15+05:00", datetime(2026, 3, 1, 5, 15, tzinfo=UTC)),
        ("2026-03-01T00:30:00-03:30", datetime(2026, 3, 1, 4, 0, tzinfo=UTC)),
        ("2026-03-01T10:15:00Z", datetime(2026, 3, 1, 10, 15, tzinfo=UTC)),
        ("2026-01-01T02:00+05:00", datetime(2025, 12, 31, 21, 0, tzinfo=UTC)),  # day before
        # Daylight saving edges (Europe/Berlin): the browser sends the offset in force.
        ("2026-03-29T01:59:59+01:00", datetime(2026, 3, 29, 0, 59, 59, tzinfo=UTC)),
        ("2026-03-29T03:00:00+02:00", datetime(2026, 3, 29, 1, 0, tzinfo=UTC)),
        ("2026-10-25T02:30:00+02:00", datetime(2026, 10, 25, 0, 30, tzinfo=UTC)),
        ("2026-10-25T02:30:00+01:00", datetime(2026, 10, 25, 1, 30, tzinfo=UTC)),
    ],
)
def test_aware_columns_convert_offsets_to_utc(
    sales: RegisteredModel, raw: str, utc: datetime
) -> None:
    [value] = parse(sales, ("filter[at_aware][lte]", raw)).values()
    assert isinstance(value, Bounds)
    assert isinstance(value.lte, datetime)
    assert value.lte == utc
    assert value.lte.utcoffset() == timedelta(0)
    assert value.lte.tzinfo is UTC


def test_the_repeated_dst_hour_is_two_different_instants(sales: RegisteredModel) -> None:
    """02:30 happens twice on 2026-10-25 in Berlin: the offset tells them apart."""
    first = parse(sales, ("filter[at_aware][gte]", "2026-10-25T02:30+02:00"))
    second = parse(sales, ("filter[at_aware][gte]", "2026-10-25T02:30+01:00"))
    assert first != second
    # And a range across the switch is one hour longer than its wall-clock span.
    across = parse(
        sales,
        ("filter[at_aware][gte]", "2026-10-25T02:00+02:00"),
        ("filter[at_aware][lte]", "2026-10-25T02:59:59.999999+01:00"),
    )["at_aware"]
    assert isinstance(across, Bounds)
    assert isinstance(across.gte, datetime)
    assert isinstance(across.lte, datetime)
    assert across.lte - across.gte == timedelta(hours=2) - timedelta(microseconds=1)


@pytest.mark.parametrize(
    "raw", ["2026-03-01T10:15+05:00", "2026-03-01T10:15Z", "2026-03-01T10:15:00-00:00"]
)
def test_naive_columns_refuse_offsets(sales: RegisteredModel, raw: str) -> None:
    error = refused(sales, ("filter[at_naive][gte]", raw))
    assert "offset" in error.message


@pytest.mark.parametrize(
    "raw",
    [
        "2026-03-01",  # a date alone is not a datetime bound
        "2026-03-01T10",
        "2026-03-01T1:15",
        "2026-03-01T10:15:1",
        "2026-03-01T24:00",  # Python 3.14 alone would read the next day's midnight
        "2026-03-01T24:00:00",
        "2026-03-01T23:59:60",  # no leap seconds
        "2026-03-01T10:60",
        "2026-02-30T10:00",
        "2026-03-01T10:15:00.1234567",
        "2026-03-01T10:15+5:00",
        "2026-03-01T10:15+05",
        "2026-03-01T10:15+0500",
        "2026-03-01T10:15+24:00",
        "2026-03-01T10:15:00+05:00:30",
        "2026-03-01 10:15",
        "2026-03-01t10:15",
        "2026-03-01T10:15z",
        "1772359200",
        "2026-03-01T10:15,5",
        "2026-03-01T10:15 05:00",  # a `+` decoded as a space
        "x" * (MAX_FILTER_DATETIME_LENGTH + 1),
    ],
)
def test_bad_datetimes_are_refused(sales: RegisteredModel, raw: str) -> None:
    refused(sales, ("filter[at_naive][gte]", raw))
    refused(sales, ("filter[at_aware][gte]", raw))


@pytest.mark.parametrize("raw", ["0001-01-01T00:30+01:00", "9999-12-31T23:30-01:00"])
def test_aware_values_outside_the_datetime_range_are_refused(
    sales: RegisteredModel, raw: str
) -> None:
    refused(sales, ("filter[at_aware][gte]", raw))


def test_datetimes_are_capped_at_40_characters(sales: RegisteredModel) -> None:
    assert MAX_FILTER_DATETIME_LENGTH == 40


# --------------------------------------------------------------------------- order of bounds


@pytest.mark.parametrize(
    ("field", "gte", "lte"),
    [
        ("qty", "5", "4"),
        ("price", "1.01", "1.00"),
        ("ratio", "0.2", "0.1"),
        ("day", "2026-03-02", "2026-03-01"),
        ("at_naive", "2026-03-01T10:00:00.000001", "2026-03-01T10:00"),
        ("at_aware", "2026-03-01T10:00+05:00", "2026-03-01T04:59:59Z"),
    ],
)
def test_gte_after_lte_is_refused(sales: RegisteredModel, field: str, gte: str, lte: str) -> None:
    error = refused(sales, (f"filter[{field}][gte]", gte), (f"filter[{field}][lte]", lte))
    assert "gte" in error.message


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("qty", "5"),
        ("price", "1.00"),
        ("day", "2026-03-01"),
        ("at_aware", "2026-03-01T10:00+05:00"),
    ],
)
def test_equal_bounds_are_one_inclusive_point(
    sales: RegisteredModel, field: str, value: str
) -> None:
    [found] = parse(
        sales, (f"filter[{field}][gte]", value), (f"filter[{field}][lte]", value)
    ).values()
    assert isinstance(found, Bounds)
    assert found.gte == found.lte


# --------------------------------------------------------------------------- relations


@pytest.mark.parametrize(
    ("field", "raw", "expected"),
    [
        ("shop_id", "3", 3),
        ("shop_id", "null", None),
        ("home_shop_id", "3", 3),
        ("code", "AB-1", "AB-1"),
        ("code", "null", None),
        ("lot", "12.5", Decimal("12.5")),
        ("lot", "-0.001", Decimal("-0.001")),
        ("lot", "9" * 40, Decimal("9" * 40)),  # never matches; still a valid filter
    ],
)
def test_relation_values_use_the_key_type(
    sales: RegisteredModel, field: str, raw: str, expected: object
) -> None:
    assert parse(sales, (f"filter[{field}]", raw)) == {field: expected}


@pytest.mark.parametrize(
    ("field", "raw"),
    [
        ("shop_id", "abc"),
        ("shop_id", "1.5"),
        ("shop_id", "+1"),
        ("shop_id", " 1"),
        ("shop_id", ""),
        ("shop_id", str(2**31)),  # past the Integer key
        ("shop_id", "\u0661"),
        ("home_shop_id", "null"),  # not nullable
        ("code", "a\x00b"),  # never bindable as text on PostgreSQL
        ("lot", "1E+999999"),  # decimal keys: plain notation only
        ("lot", "1e2"),
        ("lot", "NaN"),
        ("lot", "-Infinity"),
        ("lot", "9" * 41),  # at most 40 characters
        ("lot", "+1"),
        ("lot", "1."),
        ("lot", "\u0661"),
    ],
)
def test_bad_relation_values_are_refused(sales: RegisteredModel, field: str, raw: str) -> None:
    refused(sales, (f"filter[{field}]", raw))


# --------------------------------------------------------------------------- export


def test_exports_take_the_same_filters(sales: RegisteredModel) -> None:
    _, params = parse_export_params(
        [
            ("format", "csv"),
            ("filter[qty][gte]", "2"),
            ("filter[at_aware][lte]", "2026-03-01T10:00+05:00"),
            ("filter[shop_id]", "1"),
        ],
        sales,
    )
    assert params.filters == {
        "qty": Bounds(gte=2),
        "at_aware": Bounds(lte=datetime(2026, 3, 1, 5, 0, tzinfo=UTC)),
        "shop_id": 1,
    }
    with pytest.raises(ApiError):
        parse_export_params([("format", "csv"), ("filter[qty][gte]", "1.5")], sales)
    with pytest.raises(ApiError):
        parse_export_params([("format", "csv"), ("filter[qty]", "1")], sales)


# --------------------------------------------------------------------------- properties

SEEDS = range(8)
_KEY_PATTERN = re.compile(r"filter\[([^\[\]]+)\](?:\[(gte|lte)\])?")


def _random_key(rng: random.Random) -> str:
    parts = ["filter", "[", "]", "[", "]", "gte", "lte", "qty", "shop_id", "x", " ", "gt"]
    return "".join(rng.choice(parts) for _ in range(rng.randint(1, 7)))


@pytest.mark.parametrize("seed", SEEDS)
def test_property_keys_follow_the_strict_pattern(sales: RegisteredModel, seed: int) -> None:
    """A key is read only if it matches the ADR's pattern; everything else is a 400."""
    rng = random.Random(seed)
    for _ in range(300):
        key = _random_key(rng)
        match = _KEY_PATTERN.fullmatch(key)
        outcome = _outcome(sales, (key, "1"))
        if isinstance(outcome, ApiError):
            assert outcome.code == "invalid_query", key
            if match is None:
                assert outcome.message == "Unknown query parameter.", key
            continue
        filters = outcome
        assert match is not None, key
        name, bound = match.groups()
        assert list(filters) == [name], key
        assert isinstance(filters[name], Bounds) == (bound is not None), key


def _int_text(rng: random.Random) -> str:
    choice = rng.random()
    if choice < 0.5:
        return str(rng.randint(-(2**64), 2**64))
    if choice < 0.8:
        return str(rng.randint(-(2**31) - 5, 2**31 + 5))
    alphabet = string.digits + "-+.eE _x"
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize(
    ("field", "low", "high"),
    [
        ("qty", -(2**31), 2**31 - 1),
        ("small", -(2**15), 2**15 - 1),
        ("big", -(2**63), 2**63 - 1),
    ],
)
def test_property_integer_bounds(
    sales: RegisteredModel, seed: int, field: str, low: int, high: int
) -> None:
    rng = random.Random(seed)
    for _ in range(300):
        raw = _int_text(rng)
        valid = (
            re.fullmatch(r"-?[0-9]+", raw) is not None
            and len(raw) <= MAX_FILTER_NUMBER_LENGTH
            and low <= int(raw) <= high
        )
        try:
            filters = parse(sales, (f"filter[{field}][gte]", raw))
        except ApiError:
            assert not valid, raw
            continue
        assert valid, raw
        assert filters == {field: Bounds(gte=int(raw))}, raw


def _decimal_text(rng: random.Random) -> str:
    if rng.random() < 0.7:
        whole = str(rng.randint(-(10**20), 10**20))
        if rng.random() < 0.5:
            return f"{whole}.{rng.randint(0, 10**12)}"
        return whole
    alphabet = string.digits + "-+.eE "
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 45)))


@pytest.mark.parametrize("seed", SEEDS)
def test_property_decimal_and_float_bounds(sales: RegisteredModel, seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(300):
        raw = _decimal_text(rng)
        valid = (
            re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", raw) is not None
            and len(raw) <= MAX_FILTER_NUMBER_LENGTH
        )
        for field, convert in (("price", Decimal), ("ratio", float)):
            try:
                filters = parse(sales, (f"filter[{field}][lte]", raw))
            except ApiError:
                assert not valid, raw
                continue
            assert valid, raw
            bounds = filters[field]
            assert isinstance(bounds, Bounds)
            assert bounds.lte == convert(raw), raw
            assert type(bounds.lte) is convert, raw


def _offset_text(minutes: int) -> str:
    sign = "-" if minutes < 0 else "+"
    hours, rest = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}:{rest:02d}"


@pytest.mark.parametrize("seed", SEEDS)
def test_property_datetimes_keep_the_instant(sales: RegisteredModel, seed: int) -> None:
    """An aware bound is the same instant in UTC; a naive one is the same wall clock."""
    rng = random.Random(seed)
    start = datetime(1970, 1, 1)
    for _ in range(200):
        local = start + timedelta(
            seconds=rng.randint(0, 120 * 365 * 86400), microseconds=rng.randint(0, 999_999)
        )
        minutes = rng.choice([0, 60, -60, 300, 330, -210, 345, 840, -720, rng.randint(-1439, 1439)])
        text = local.isoformat(timespec="microseconds")
        with_offset = text + _offset_text(minutes)
        tz = timezone(timedelta(minutes=minutes))
        [aware] = parse(sales, ("filter[at_aware][gte]", with_offset)).values()
        assert isinstance(aware, Bounds)
        assert aware.gte == local.replace(tzinfo=tz), with_offset
        assert isinstance(aware.gte, datetime)
        assert aware.gte.tzinfo is UTC, with_offset
        assert parse(sales, ("filter[at_naive][gte]", text)) == {"at_naive": Bounds(gte=local)}
        with pytest.raises(ApiError):
            parse(sales, ("filter[at_naive][gte]", with_offset))


@pytest.mark.parametrize("seed", SEEDS)
def test_property_bound_order(sales: RegisteredModel, seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(200):
        a, b = rng.randint(-1000, 1000), rng.randint(-1000, 1000)
        items = (("filter[qty][gte]", str(a)), ("filter[qty][lte]", str(b)))
        if a <= b:
            assert parse(sales, *items) == {"qty": Bounds(gte=a, lte=b)}
        else:
            refused(sales, *items)


def test_tashkent_example(sales: RegisteredModel) -> None:
    """The docs' table: 09:00 in Tashkent (UTC+5) is 04:00 UTC."""
    [value] = parse(sales, ("filter[at_aware][gte]", "2026-03-01T09:00+05:00")).values()
    assert isinstance(value, Bounds)
    assert value.gte == datetime(2026, 3, 1, 9, 0, tzinfo=TASHKENT)
    assert value.gte == datetime(2026, 3, 1, 4, 0, tzinfo=UTC)
