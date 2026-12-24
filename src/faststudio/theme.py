"""Brand the admin: primary color, logo, favicon and font (ADR-0026).

A `Theme` is checked and its files are read when it is created; it is then
immutable and self-contained. Pass it as ``Admin(theme=...)``::

    from pathlib import Path

    from faststudio.theme import Theme

    theme = Theme(
        primary="#1d4ed8",
        primary_dark="#60a5fa",
        logo=Path("static/logo.svg"),
        favicon=Path("static/favicon.png"),
        font_family="Inter",
        font_file=Path("static/Inter.woff2"),
    )

The primary color is also used as text, so it needs a WCAG contrast of at
least 4.5:1 against the admin's background: `primary` in light mode,
`primary_dark` in dark mode. Without `primary_dark`, dark mode keeps
FastStudio's own colors.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, NoReturn

from faststudio._files import sniff_raster
from faststudio.exceptions import ConfigurationError

__all__ = ["Theme"]

_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}){1,2}")
_FONT_FAMILY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,63}")
#: `--fs-background` of `frontend/src/index.css`, light and `.dark`, in sRGB (a test pins them).
_LIGHT_BACKGROUND = "#fcfcfc"
_DARK_BACKGROUND = "#0a0d14"
#: WCAG 1.4.3: the primary color is also used as text.
_MIN_CONTRAST = 4.5
#: `--fs-font` of `frontend/src/index.css` (a test pins it): the system stack.
_DEFAULT_FONT_STACK = (
    '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", "Noto Sans", '
    'Arial, sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol", '
    '"Noto Color Emoji"'
)
_MAX_LOGO_BYTES = 512 * 1024
_MAX_FAVICON_BYTES = 64 * 1024
_MAX_FONT_BYTES = 1024 * 1024
_UTF8_BOM = b"\xef\xbb\xbf"
_XML_SPACE = b" \t\r\n"
_ICO = b"\x00\x00\x01\x00"
_WOFF2 = b"wOF2"
#: WOFF2 header length, and the offset of its numTables field (WOFF2 spec 3).
_WOFF2_HEADER = 48
_WOFF2_NUM_TABLES = 12
#: WOFF2 known-table indexes (WOFF2 spec 5.1): glyf, loca, fvar; 63 means a 4-byte tag follows.
_GLYF, _LOCA, _FVAR, _ARBITRARY_TAG = 10, 11, 47, 63
#: The null transform of glyf and loca is version 3; of every other table, 0.
_GLYF_NULL_TRANSFORM = 3
_BASE128_MAX_BYTES = 5
_VARIABLE_WEIGHT = "100 900"
_STATIC_WEIGHT = "400"


class _Asset(NamedTuple):
    """A validated branding file (private)."""

    data: bytes
    media_type: str
    extension: str


@dataclass(frozen=True, init=False, kw_only=True, repr=False, slots=True)
class Theme:
    """The admin's look: colors, logo, favicon and font (ADR-0026).

    Every argument is optional and keyword-only; `None` keeps FastStudio's own.
    The fields are keyword-only too, so ``match`` takes keyword patterns only
    (``case Theme(primary=color)``).

    Args:
        primary: The primary color in light mode, ``"#rgb"`` or ``"#rrggbb"``.
            Needs a contrast of at least 4.5:1 against the light background.
        primary_dark: The primary color in dark mode; needs 4.5:1 against the
            dark background. ``None`` keeps FastStudio's dark colors.
        logo: A PNG, JPEG, WebP or SVG file of at most 512 KiB, shown in the
            header and on the login page.
        logo_dark: The logo in dark mode (same rules); defaults to `logo`.
        favicon: A PNG or ICO file of at most 64 KiB.
        font_family: The font's family name: letters, digits, spaces, ``_``
            and ``-``, at most 64 characters. Used before the system fonts.
        font_file: One WOFF2 file of at most 1 MiB for `font_family`. A
            variable font covers weights 100 to 900; another is declared 400.

    Raises:
        ConfigurationError: if a value is invalid, a color lacks contrast, or
            a file is missing, too large or of another type. Types come from
            the file's content, never its name.

    """

    primary: str | None
    primary_dark: str | None
    logo: Path | None
    logo_dark: Path | None
    favicon: Path | None
    font_family: str | None
    font_file: Path | None
    # Not constructor arguments: `dataclasses.replace()` passes only the seven
    # options to `__init__`, which validates them and reads the files again.
    _logo: _Asset | None = field(init=False, repr=False)
    _logo_dark: _Asset | None = field(init=False, repr=False)
    _favicon: _Asset | None = field(init=False, repr=False)
    _font: _Asset | None = field(init=False, repr=False)
    _font_weight: str | None = field(init=False, repr=False)

    def __init__(
        self,
        *,
        primary: str | None = None,
        primary_dark: str | None = None,
        logo: Path | None = None,
        logo_dark: Path | None = None,
        favicon: Path | None = None,
        font_family: str | None = None,
        font_file: Path | None = None,
    ) -> None:
        """Check every value and read the files once."""
        light = _color("primary", primary)
        dark = _color("primary_dark", primary_dark)
        if light is not None:
            _check_contrast("primary", light, _LIGHT_BACKGROUND, "light")
        if dark is not None:
            _check_contrast("primary_dark", dark, _DARK_BACKGROUND, "dark")
        family = _font_family(font_family)
        for name, path in (
            ("logo", logo),
            ("logo_dark", logo_dark),
            ("favicon", favicon),
            ("font_file", font_file),
        ):
            _check_path(name, path)
        if logo_dark is not None and logo is None:
            _fail("Theme: logo_dark needs logo (the light-mode logo).")
        if font_file is not None and family is None:
            _fail("Theme: font_file needs font_family (the name the font is declared with).")
        font = None if font_file is None else _font_asset(font_file)
        values: dict[str, object] = {
            "primary": light,
            "primary_dark": dark,
            "logo": logo,
            "logo_dark": logo_dark,
            "favicon": favicon,
            "font_family": family,
            "font_file": font_file,
            "_logo": None if logo is None else _logo_asset("logo", logo),
            "_logo_dark": None if logo_dark is None else _logo_asset("logo_dark", logo_dark),
            "_favicon": None if favicon is None else _favicon_asset(favicon),
            "_font": font,
            "_font_weight": None if font is None else _font_weight(font.data),
        }
        for name, value in values.items():
            object.__setattr__(self, name, value)

    def __repr__(self) -> str:
        """Show the options that are set; never the file bytes."""
        options = (
            ("primary", self.primary),
            ("primary_dark", self.primary_dark),
            ("logo", self.logo),
            ("logo_dark", self.logo_dark),
            ("favicon", self.favicon),
            ("font_family", self.font_family),
            ("font_file", self.font_file),
        )
        shown = ", ".join(f"{name}={value!r}" for name, value in options if value is not None)
        return f"Theme({shown})"


def _fail(message: str) -> NoReturn:
    raise ConfigurationError(message)


def _color(name: str, value: object) -> str | None:
    """`#rgb` or `#rrggbb`, as lowercase `#rrggbb`."""
    if value is None:
        return None
    if not isinstance(value, str) or _COLOR.fullmatch(value) is None:
        _fail(f"Theme: {name} must be a color like '#3366ff' or '#36f', got {value!r}.")
    digits = value[1:].lower()
    if len(digits) == 3:  # noqa: PLR2004 - "#rgb"
        digits = "".join(digit * 2 for digit in digits)
    return f"#{digits}"


def _luminance(color: str) -> float:
    """WCAG 2 relative luminance of a `#rrggbb` color."""

    def channel(offset: int) -> float:
        value = int(color[offset : offset + 2], 16) / 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4  # noqa: PLR2004

    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)


def _contrast_ratio(first: str, second: str) -> float:
    """WCAG 2 contrast ratio of two `#rrggbb` colors, from 1 to 21."""
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _foreground(color: str) -> str:
    """Black or white, whichever contrasts more with `color` (always at least 4.58:1)."""
    black, white = "#000000", "#ffffff"
    return black if _contrast_ratio(color, black) > _contrast_ratio(color, white) else white


def _check_contrast(name: str, color: str, background: str, mode: str) -> None:
    ratio = _contrast_ratio(color, background)
    if ratio >= _MIN_CONTRAST:
        return
    shown = f"{int(ratio * 100) / 100:.2f}"  # never rounded up to a pass
    advice = (
        "Choose a darker primary; for a light brand color, set it as primary_dark "
        "(dark mode) and leave primary unset."
        if mode == "light"
        else "Choose a lighter primary_dark."
    )
    _fail(
        f"Theme: {name} {color} has a contrast ratio of {shown}:1 against the {mode} "
        f"background {background}; links and text in that color need at least 4.5:1. {advice}"
    )


def _font_family(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _FONT_FAMILY.fullmatch(value) is None:
        _fail(
            "Theme: font_family must be 1 to 64 ASCII letters, digits, spaces, '_' or '-', "
            f"starting with a letter or digit, got {value!r}."
        )
    return value


def _check_path(name: str, value: object) -> None:
    if value is not None and not isinstance(value, Path):
        _fail(f"Theme: {name} must be a pathlib.Path, got {type(value).__name__}.")


def _read(name: str, path: Path, cap: int) -> bytes:
    """Read a regular file of at most `cap` bytes, once."""
    not_regular = f"Theme: {name} must be a regular file: {path}."
    # O_NONBLOCK: opening a FIFO or a device swapped in after `is_file()` never
    # blocks; the descriptor is then checked, so only a regular file is read.
    # Windows has none of these but O_BINARY, and no FIFOs in the filesystem.
    flags = os.O_RDONLY
    for flag in ("O_NONBLOCK", "O_NOCTTY", "O_CLOEXEC", "O_BINARY"):
        flags |= getattr(os, flag, 0)
    try:
        if not path.is_file():
            _fail(not_regular)
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):  # swapped since the check
                _fail(not_regular)
            data = handle.read(cap + 1)
    except OSError as exc:
        msg = f"Theme: {name} could not be read: {path} ({type(exc).__name__})."
        raise ConfigurationError(msg) from exc
    if len(data) > cap:
        _fail(f"Theme: {name} is larger than {_size(cap)}: {path}.")
    return data


def _size(cap: int) -> str:
    """`1 MiB`, `512 KiB`: the caps as the docs write them."""
    mebibyte = 1024 * 1024
    return f"{cap // mebibyte} MiB" if cap % mebibyte == 0 else f"{cap // 1024} KiB"


def _is_svg(data: bytes) -> bool:
    """After an optional UTF-8 BOM and whitespace, `<?xml` or `<svg` (ADR-0026 §2)."""
    text = data.removeprefix(_UTF8_BOM).lstrip(_XML_SPACE)
    return text.startswith((b"<?xml", b"<svg"))


def _logo_asset(name: str, path: Path) -> _Asset:
    data = _read(name, path, _MAX_LOGO_BYTES)
    found = sniff_raster(data)
    if found == "image/gif":
        _fail(f"Theme: {name} must be a PNG, JPEG, WebP or SVG file; GIF is not accepted: {path}.")
    if found is not None:
        return _Asset(data, found, {"image/png": "png", "image/jpeg": "jpg"}.get(found, "webp"))
    if _is_svg(data):
        return _Asset(data, "image/svg+xml", "svg")
    return _fail(f"Theme: {name} must be a PNG, JPEG, WebP or SVG file: {path}.")


def _favicon_asset(path: Path) -> _Asset:
    data = _read("favicon", path, _MAX_FAVICON_BYTES)
    if sniff_raster(data) == "image/png":
        return _Asset(data, "image/png", "png")
    if data.startswith(_ICO):
        return _Asset(data, "image/x-icon", "ico")
    return _fail(f"Theme: favicon must be a PNG or ICO file: {path}.")


def _font_asset(path: Path) -> _Asset:
    data = _read("font_file", path, _MAX_FONT_BYTES)
    try:
        _woff2_tags(data)
    except _MalformedFontError:
        _fail(f"Theme: font_file must be a WOFF2 font: {path}.")
    return _Asset(data, "font/woff2", "woff2")


def _font_weight(data: bytes) -> str:
    """Return `100 900` for a variable font (an `fvar` table), else `400`."""
    tags = _woff2_tags(data)
    return _VARIABLE_WEIGHT if _FVAR in tags or b"fvar" in tags else _STATIC_WEIGHT


class _MalformedFontError(ValueError):
    """Not a WOFF2 file, or its table directory is cut short or invalid (private)."""


def _woff2_tags(data: bytes) -> list[int | bytes]:
    """Read the table tags of a WOFF2 table directory, which is never compressed.

    Each tag is a known-table index or, for index 63, the 4-byte tag.

    Raises:
        _MalformedFontError: for anything but a well-formed WOFF2 table directory.

    """
    count = int.from_bytes(data[_WOFF2_NUM_TABLES : _WOFF2_NUM_TABLES + 2], "big")
    if not data.startswith(_WOFF2) or len(data) < _WOFF2_HEADER or count == 0:
        raise _MalformedFontError
    offset = _WOFF2_HEADER
    tags: list[int | bytes] = []
    for _ in range(count):
        flags = _byte(data, offset)
        offset += 1
        index, version = flags & 0x3F, flags >> 6
        tag: int | bytes = index
        if index == _ARBITRARY_TAG:
            tag = data[offset : offset + 4]
            offset += 4
            if offset > len(data):
                raise _MalformedFontError
        offset = _skip_base128(data, offset)  # origLength
        null = _GLYF_NULL_TRANSFORM if index in {_GLYF, _LOCA} else 0
        if version != null:
            offset = _skip_base128(data, offset)  # transformLength
        tags.append(tag)
    return tags


def _byte(data: bytes, offset: int) -> int:
    if offset >= len(data):
        raise _MalformedFontError
    return data[offset]


def _skip_base128(data: bytes, offset: int) -> int:
    """Return the offset after a UIntBase128 at `offset` (WOFF2 spec 4)."""
    value = 0
    for position in range(_BASE128_MAX_BYTES):
        byte = _byte(data, offset + position)
        if (position == 0 and byte == 0x80) or value & 0xFE000000:  # noqa: PLR2004
            raise _MalformedFontError  # a leading zero, or more than 32 bits
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return offset + position + 1
    raise _MalformedFontError
