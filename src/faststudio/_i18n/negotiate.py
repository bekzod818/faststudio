"""`Accept-Language` negotiation: an RFC 4647 lookup (ADR-0025 §2, threat model T13a).

The header is client input of any size and shape, so parsing is bounded and
total: only the first `MAX_HEADER_BYTES` bytes (cut at the last comma) and the
first `MAX_TAGS` tags are read, a tag longer than `MAX_TAG_LENGTH` or otherwise
malformed is skipped, and nothing raises. The result is always one of the
configured locales.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

MAX_HEADER_BYTES = 256
MAX_TAGS = 16
MAX_TAG_LENGTH = 35
# RFC 4647 language-range: `*` or 1*8ALPHA *("-" 1*8alphanum).
_RANGE = re.compile(r"\*|[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*")
# RFC 9110 qvalue.
_QVALUE = re.compile(r"0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?")


def _weight(params: list[str]) -> float | None:
    """Return the `q` of a range (1 without one), or None for malformed parameters."""
    if not params:
        return 1.0
    if len(params) != 1:
        return None
    name, _, value = params[0].strip().partition("=")
    if name.strip().lower() != "q" or not _QVALUE.fullmatch(value.strip()):
        return None
    return float(value)


def _ranges(raw: bytes) -> list[tuple[float, str]]:
    """Well-formed ranges with a weight above 0, best first (ties keep header order)."""
    if len(raw) > MAX_HEADER_BYTES:
        raw = raw[:MAX_HEADER_BYTES]
        raw = raw[: max(raw.rfind(b","), 0)]
    items = [item for item in raw.decode("latin-1").split(",") if item.strip()][:MAX_TAGS]
    ranges: list[tuple[float, str]] = []
    for item in items:
        tag, *params = item.split(";")
        tag = tag.strip()
        weight = _weight(params)
        if len(tag) > MAX_TAG_LENGTH or not _RANGE.fullmatch(tag) or weight is None:
            continue
        if tag != "*" and weight > 0:
            ranges.append((weight, tag.lower()))
    ranges.sort(key=lambda entry: -entry[0])  # stable: equal weights keep their order
    return ranges


def _lookup(tag: str, available: dict[str, str]) -> str | None:
    """Truncate `tag` from the right until it names an available locale (RFC 4647 §3.4)."""
    subtags = tag.split("-")
    while subtags:
        found = available.get("-".join(subtags))
        if found is not None:
            return found
        subtags.pop()
        if subtags and len(subtags[-1]) == 1:  # never end on a singleton such as `x`
            subtags.pop()
    return None


def negotiate(header: bytes | None, locales: Sequence[str], default: str) -> str:
    """Return the configured locale that best matches `header`, else `default`.

    With a single configured locale the header is not parsed at all.
    """
    if len(locales) == 1:
        return locales[0]
    if not header:
        return default
    available = {locale.lower(): locale for locale in locales}
    for _, tag in _ranges(header):
        found = _lookup(tag, available)
        if found is not None:
            return found
    return default
