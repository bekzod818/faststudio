"""Localizable messages of Pydantic validation issues (ADR-0025 §4).

English keeps Pydantic's own `msg` unchanged (`Text.english`); for other
locales a fixed table of issue types maps `type` and `ctx` to catalog
entries. `ctx` is read here only: it never reaches a response.
"""

from __future__ import annotations

from collections.abc import Mapping

from faststudio._i18n.text import Param, Text

#: Translated issue types: placeholder -> `ctx` key. `count` selects the plural form.
_TABLE: Mapping[str, Mapping[str, str]] = {
    "missing": {},
    "extra_forbidden": {},
    "string_too_short": {"count": "min_length"},
    "string_too_long": {"count": "max_length"},
    "string_type": {},
    "int_parsing": {},
    "float_parsing": {},
    "decimal_parsing": {},
    "bool_parsing": {},
    "date_parsing": {},
    "datetime_parsing": {},
    "greater_than_equal": {"ge": "ge"},
    "less_than_equal": {"le": "le"},
    "enum": {"expected": "expected"},
    "literal_error": {"expected": "expected"},
}
PYDANTIC_TYPES = frozenset(_TABLE)


def _own_text(msg: str, context: Mapping[str, object]) -> str:
    """`Value error, <Text>` raised by FastStudio's own validators (`schemas/_dynamic.py`)."""
    error = context.get("error")
    if isinstance(error, ValueError) and len(error.args) == 1 and isinstance(error.args[0], Text):
        return Text.english(msg, "issue.value_error", error=error.args[0])
    return msg


def issue_message(error: Mapping[str, object]) -> str:
    """Return the issue's `msg`, as a `Text` when it can be translated.

    Issue types outside the table, host validators' texts and errors without
    the expected `ctx` keep Pydantic's English text as a plain `str`.
    """
    msg, kind, ctx = error.get("msg"), error.get("type"), error.get("ctx")
    if not isinstance(msg, str) or not msg or not isinstance(kind, str):
        return str(msg or "")
    context: Mapping[str, object] = ctx if isinstance(ctx, Mapping) else {}
    if kind == "value_error":
        return _own_text(msg, context)
    keys = _TABLE.get(kind)
    if keys is None:
        return msg
    params: dict[str, Param] = {}
    for name, key in keys.items():
        value = context.get(key)
        if name == "count":
            if not isinstance(value, int) or isinstance(value, bool):
                return msg
            params[name] = value
        elif value is None:
            return msg
        else:
            params[name] = str(value)
    return Text.english(msg, f"pydantic.{kind}", **params)
