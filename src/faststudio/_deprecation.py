"""Deprecation machinery (ADR-0029 §2; M69). Private: use it only inside FastStudio.

Five kinds of target, each emitting `FastStudioDeprecationWarning` with a
message that names the replacement and the removal version:

- a callable: decorate it with `deprecated(...)`;
- an alias name: ``__getattr__ = alias_getattr(__name__, ALIASES)`` at module
  level, where ``ALIASES`` maps each old name to an `Alias`;
- a keyword argument: decorate the function or method (``Admin.__init__``
  included) with `renamed_keyword(old, new, ...)`;
- a `ModelAdmin` option: add a `Renamed` to `_OPTIONS`; ``register()`` warns
  once per registration and validates the value under its new name;
- a CLI flag: add a `Renamed` to `_CLI_FLAGS[command]`; the CLI renames it
  before parsing, prints a warning to stderr and, when `main()` is called
  from Python, emits the warning (the console script only prints; see the
  limits below).

Using an old name together with its new one raises `ConfigurationError`.

Every warning points at the first frame outside the ``faststudio`` package
(skipping importlib's internal frames, as `warnings.warn` does), so it lands
on the user's line however deep inside FastStudio it is raised.

Known limits, to resolve before the first real deprecation of that kind
(CONTRIBUTING.md, "Stability rules"). ADR-0029 §2 requires that a
deprecation never turns type-checked host code into an error and, where
PEP 702 applies, that type checkers see the old name as deprecated; the
first three do not meet that yet:
- `deprecated` does not apply ``typing_extensions.deprecated``, so type
  checkers see the callable as a normal one;
- `renamed_keyword` keeps only the new signature, so a type checker reports
  the old keyword as unknown, not as deprecated;
- a module ``__getattr__`` from `alias_getattr` makes type checkers accept
  any attribute of that module; pair each alias with a ``TYPE_CHECKING``
  declaration marked ``@deprecated``;
- `Renamed` is a plain rename, with no value conversion, and only a plain
  option may be renamed (permission hooks and ``visible_rows`` are read from
  the class at request time);
- argparse abbreviations of an old or new CLI flag are not recognised, and
  the console script's flag warning bypasses the warning filters;
- a coroutine started with ``create_task`` is attributed to asyncio's frame.
"""

from __future__ import annotations

import functools
import importlib
import inspect
import os
import sys
import warnings
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any, ParamSpec, TypeVar, cast

from faststudio.exceptions import ConfigurationError, FastStudioDeprecationWarning

_P = ParamSpec("_P")
_R = TypeVar("_R")

#: Frames whose file is under this directory are FastStudio's. Not resolved:
#: frame file names are the import paths, symlinks and all.
_PACKAGE = str(Path(__file__).parent) + os.sep


@dataclass(frozen=True, slots=True)
class Renamed:
    """``old`` was renamed to ``new`` in ``since``; ``old`` is removed in ``removed_in``."""

    old: str
    new: str
    since: str
    removed_in: str


@dataclass(frozen=True, slots=True)
class Alias:
    """A deprecated module attribute: ``target`` is the dotted path of its replacement."""

    target: str
    since: str
    removed_in: str


#: Deprecated `ModelAdmin` options by old name. Empty until an option is renamed.
_OPTIONS: dict[str, Renamed] = {}

#: Deprecated CLI flags (``--old``) by command, then by old flag. Empty until one is renamed.
_CLI_FLAGS: dict[str, dict[str, Renamed]] = {}


def message(what: str, *, since: str, removed_in: str, replacement: str) -> str:
    """Return the warning text: what is deprecated, since when, its removal and replacement."""
    return (
        f"`{what}` is deprecated since {since} and will be removed in {removed_in}; "
        f"use `{replacement}`."
    )


def _is_internal(frame: FrameType) -> bool:
    """Importlib's frames, which `warnings.warn` skips when counting `stacklevel`."""
    filename = frame.f_code.co_filename
    return "importlib" in filename and "_bootstrap" in filename


def _next_external(frame: FrameType | None) -> FrameType | None:
    while frame is not None and _is_internal(frame):
        frame = frame.f_back
    return frame


def emit(text: str) -> None:
    """Warn with `text`, attributed to the first caller outside FastStudio.

    The `stacklevel` is counted the way `warnings.warn` counts it: from this
    frame (level 1), one per frame that is not importlib's.
    """
    frame: FrameType | None = sys._getframe()
    level = 1
    while frame is not None and frame.f_code.co_filename.startswith(_PACKAGE):
        frame = _next_external(frame.f_back)
        level += 1
    warnings.warn(text, FastStudioDeprecationWarning, stacklevel=level)


# --------------------------------------------------------------------------- callables


def deprecated(
    *, since: str, removed_in: str, replacement: str
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Deprecate a function or method: every call warns, then runs it unchanged.

    A coroutine function stays one; it warns when awaited.
    """

    def decorate(func: Callable[_P, _R]) -> Callable[_P, _R]:
        text = message(
            f"{func.__module__}.{func.__qualname__}",
            since=since,
            removed_in=removed_in,
            replacement=replacement,
        )
        if inspect.iscoroutinefunction(func):
            coroutine = cast("Callable[_P, Awaitable[Any]]", func)

            @functools.wraps(func)
            async def awaiting(*args: _P.args, **kwargs: _P.kwargs) -> Any:  # noqa: ANN401
                emit(text)
                return await coroutine(*args, **kwargs)

            return cast("Callable[_P, _R]", awaiting)

        @functools.wraps(func)
        def calling(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            emit(text)
            return func(*args, **kwargs)

        return calling

    return decorate


# --------------------------------------------------------------------------- alias names


def alias_getattr(module: str, aliases: Mapping[str, Alias]) -> Callable[[str], object]:
    """Return a module-level ``__getattr__`` resolving each deprecated name in `aliases`.

    `aliases` is read at lookup time. Other names raise `AttributeError` as usual.
    """

    def __getattr__(name: str) -> object:  # noqa: N807  # the module hook's name
        alias = aliases.get(name)
        if alias is None:
            msg = f"module {module!r} has no attribute {name!r}"
            raise AttributeError(msg)
        emit(
            message(
                f"{module}.{name}",
                since=alias.since,
                removed_in=alias.removed_in,
                replacement=alias.target,
            )
        )
        path, _, attr = alias.target.rpartition(".")
        value: object = getattr(importlib.import_module(path), attr)
        return value

    return __getattr__


# --------------------------------------------------------------------------- keywords


def renamed_keyword(
    old: str, new: str, *, since: str, removed_in: str
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Accept keyword `old` as a deprecated name of `new` (stack one per keyword).

    ``Admin.__init__`` is named ``Admin`` in the message.
    """
    rename = Renamed(old=old, new=new, since=since, removed_in=removed_in)

    def decorate(func: Callable[_P, _R]) -> Callable[_P, _R]:
        owner = func.__qualname__.removesuffix(".__init__")
        if inspect.iscoroutinefunction(func):
            coroutine = cast("Callable[_P, Awaitable[Any]]", func)

            @functools.wraps(func)
            async def awaiting(*args: _P.args, **kwargs: _P.kwargs) -> Any:  # noqa: ANN401
                _rename_keyword(owner, rename, kwargs)
                return await coroutine(*args, **kwargs)

            return cast("Callable[_P, _R]", awaiting)

        @functools.wraps(func)
        def calling(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            _rename_keyword(owner, rename, kwargs)
            return func(*args, **kwargs)

        return calling

    return decorate


def _rename_keyword(owner: str, rename: Renamed, kwargs: dict[str, Any]) -> None:
    if rename.old not in kwargs:
        return
    if rename.new in kwargs:
        msg = f"{owner}(): pass `{rename.new}` only; `{rename.old}` is its deprecated name."
        raise ConfigurationError(msg)
    emit(
        message(
            f"{owner}({rename.old}=...)",
            since=rename.since,
            removed_in=rename.removed_in,
            replacement=f"{owner}({rename.new}=...)",
        )
    )
    kwargs[rename.new] = kwargs.pop(rename.old)


# --------------------------------------------------------------------------- ModelAdmin options


def is_deprecated_option(name: str) -> bool:
    """Whether `name` is a deprecated `ModelAdmin` option (so not an unknown one)."""
    return name in _OPTIONS


def renamed_options(cls: type, base: type) -> dict[str, object]:
    """Warn once for each deprecated option `cls` sets; return their values by new name.

    An option is set when a class of `cls`'s MRO other than `base` (``ModelAdmin``)
    and `object` defines it. Called once per ``register()``.
    """
    defines = [klass for klass in cls.__mro__ if klass not in (base, object)]
    found: dict[str, object] = {}
    for old, rename in _OPTIONS.items():
        if not any(old in vars(klass) for klass in defines):
            continue
        if any(rename.new in vars(klass) for klass in defines):
            msg = (
                f"{cls.__name__}: set `{rename.new}` only; `{old}` is its deprecated name "
                f"(removed in {rename.removed_in})."
            )
            raise ConfigurationError(msg)
        emit(
            message(
                f"{cls.__name__}.{old}",
                since=rename.since,
                removed_in=rename.removed_in,
                replacement=f"{cls.__name__}.{rename.new}",
            )
        )
        found[rename.new] = getattr(cls, old)
    return found


# --------------------------------------------------------------------------- CLI flags


def renamed_cli_flags(command: str, args: Sequence[str]) -> tuple[list[str], list[str]]:
    """Rename `command`'s deprecated flags in `args`; return them and one message per flag.

    ``--old`` and ``--old=value`` are renamed; nothing after ``--`` is.
    """
    flags = _CLI_FLAGS.get(command, {})
    renamed: list[str] = []
    used: dict[str, Renamed] = {}
    seen: set[str] = set()
    for index, arg in enumerate(args):
        if arg == "--":
            renamed.extend(args[index:])
            break
        flag, equals, value = arg.partition("=")
        seen.add(flag)
        rename = flags.get(flag)
        if rename is None:
            renamed.append(arg)
            continue
        used.setdefault(flag, rename)
        renamed.append(f"{rename.new}{equals}{value}")
    messages: list[str] = []
    for rename in used.values():
        if rename.new in seen:
            msg = (
                f"faststudio {command}: pass `{rename.new}` only; "
                f"`{rename.old}` is its deprecated name."
            )
            raise ConfigurationError(msg)
        messages.append(
            message(
                f"faststudio {command} {rename.old}",
                since=rename.since,
                removed_in=rename.removed_in,
                replacement=rename.new,
            )
        )
    return renamed, messages


def warn_cli_flags(
    messages: Sequence[str], report: Callable[[str], None], *, emit_warning: bool
) -> None:
    """Print each message through `report` (stderr); also warn unless run as the console script.

    The console script's frame is ``__main__``, where Python would print the
    warning a second time; programmatic ``main()`` callers (tests) get it.
    """
    for text in messages:
        report(f"Warning: {text}")
        if emit_warning:
            emit(text)
