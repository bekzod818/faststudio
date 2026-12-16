"""Accept-Language negotiation (ADR-0025 §2, threat model T13a)."""

from __future__ import annotations

import random
import string

import pytest

from faststudio._i18n import negotiate as negotiate_module
from faststudio._i18n.negotiate import MAX_HEADER_BYTES, MAX_TAG_LENGTH, MAX_TAGS, negotiate

LOCALES = ("en", "uz", "ru")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "en"),
        (b"", "en"),
        (b"ru", "ru"),
        (b"RU-ru", "ru"),
        (b"Uz-Latn-UZ", "uz"),
        (b"uz-Cyrl", "uz"),  # no Cyrillic catalog yet: truncated to uz
        (b"uz-Cyrl-UZ-x-private", "uz"),
        (b"fr, ru;q=0.5, uz;q=0.8", "uz"),
        (b"ru;q=0.5, uz;q=0.5", "ru"),  # ties keep header order
        (b"uz;q=0.5,ru;q=0.5", "uz"),
        (b"de-DE,de;q=0.9,en-US;q=0.8,ru;q=0.7", "en"),
        (b"*", "en"),
        (b"*;q=1, ru;q=0.1", "ru"),
        (b"ru;q=0", "en"),
        (b"ru;q=0.000, uz;q=0.001", "uz"),
        (b"ru;Q=0.4, uz;q=0.3", "ru"),
        (b"ru ; q=0.4 , uz ;q=0.5", "uz"),
        (b"ru;q=abc, uz", "uz"),  # malformed weight: the tag is skipped
        (b"ru;q=1.5, uz;q=0.1", "uz"),
        (b"ru;q=0.1234, uz;q=0.1", "uz"),
        (b"ru;q=, uz;q=0.1", "uz"),
        (b"ru;level=1, uz;q=0.1", "uz"),  # Accept-Language has no other parameters
        (b"r_u, uz;q=0.1", "uz"),
        (b"ru-, uz;q=0.1", "uz"),
        (b"-ru, uz;q=0.1", "uz"),
        (b"ru-abcdefghi, uz;q=0.1", "uz"),  # a subtag over 8 characters
        (b"\xff\xfe, ru", "ru"),
        (b",,, ,ru", "ru"),
        (b"zh-a-ru", "en"),  # a singleton is dropped together with its subtag
        (b"en-GB;q=0.2, ru-RU;q=0.9", "ru"),
    ],
)
def test_lookup(header: bytes | None, expected: str) -> None:
    assert negotiate(header, LOCALES, "en") == expected


def test_no_match_gives_the_default() -> None:
    assert negotiate(b"fr", LOCALES, "uz") == "uz"
    assert negotiate(b"fr", ("ru", "en"), "ru") == "ru"


def test_only_configured_locales_match() -> None:
    assert negotiate(b"uz", ("en", "ru"), "en") == "en"


def test_a_long_tag_is_skipped() -> None:
    long_tag = "ru-" + "-".join(["abcdefgh"] * 4)  # well-formed but over 35 characters
    assert len(long_tag) > MAX_TAG_LENGTH
    assert negotiate(f"{long_tag}, uz;q=0.1".encode(), LOCALES, "en") == "uz"
    edge = "ru-" + "-".join(["abcdefgh"] * 3) + "-abcde"  # exactly 35
    assert len(edge) == MAX_TAG_LENGTH
    assert negotiate(edge.encode(), LOCALES, "en") == "ru"


def test_only_the_first_tags_count() -> None:
    within = ",".join(["fr"] * (MAX_TAGS - 1) + ["ru"])
    beyond = ",".join(["fr"] * MAX_TAGS + ["ru"])
    assert negotiate(within.encode(), LOCALES, "en") == "ru"
    assert negotiate(beyond.encode(), LOCALES, "en") == "en"


def test_empty_items_do_not_count_as_tags() -> None:
    header = ",".join([""] * 40 + ["ru"])
    assert negotiate(header.encode(), LOCALES, "en") == "ru"


def test_only_the_first_bytes_count_cut_at_the_last_comma() -> None:
    padding = " " * (MAX_HEADER_BYTES - 10)
    assert negotiate(f"de{padding},ru".encode(), LOCALES, "en") == "ru"
    beyond = "de" + " " * MAX_HEADER_BYTES + ",ru"
    assert negotiate(beyond.encode(), LOCALES, "en") == "en"
    # The cut lands inside "rux": without cutting at the comma, "ru" would match.
    partial = "de" + " " * (MAX_HEADER_BYTES - 5) + ",rux"
    assert len(partial.encode()) == MAX_HEADER_BYTES + 1
    assert negotiate(partial.encode(), LOCALES, "en") == "en"


def test_a_long_header_without_a_comma_matches_nothing() -> None:
    assert negotiate(b"ru" + b" " * MAX_HEADER_BYTES, LOCALES, "uz") == "uz"


def test_a_single_locale_never_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(raw: bytes) -> list[tuple[float, str]]:
        raise AssertionError(raw)

    monkeypatch.setattr(negotiate_module, "_ranges", explode)
    assert negotiate(b"en", ("ru",), "ru") == "ru"


_ALPHABET = string.ascii_letters + string.digits + "-_;=,.* \t\x00\xffé"


def _random_header(rng: random.Random) -> bytes:
    choice = rng.random()
    if choice < 0.3:
        return rng.randbytes(rng.randint(0, 600))
    if choice < 0.6:
        text = "".join(rng.choice(_ALPHABET) for _ in range(rng.randint(0, 400)))
        return text.encode("utf-8")
    tags = []
    for _ in range(rng.randint(0, 30)):
        tag = rng.choice(["en", "uz", "ru", "fr", "*", "uz-Cyrl", "ru-RU", "x", ""])
        tag += "-" + "".join(rng.choices(string.ascii_letters, k=rng.randint(0, 12)))
        if rng.random() < 0.5:
            tag += f";q={rng.choice(['0', '1', '0.5', '1.000', '2', 'x', '0.0001', ''])}"
        tags.append(tag)
    return ",".join(tags).encode()


@pytest.mark.parametrize("seed", range(20))
def test_arbitrary_headers_never_raise_and_give_a_configured_locale(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(250):
        header = _random_header(rng)
        locales = tuple(rng.sample(LOCALES, rng.randint(1, 3)))
        default = rng.choice(locales)
        assert negotiate(header, locales, default) in locales
