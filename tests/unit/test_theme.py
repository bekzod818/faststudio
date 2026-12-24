"""`faststudio.theme.Theme`: validation, files and the generated stylesheet (ADR-0026 §1-4)."""

from __future__ import annotations

import dataclasses
import math
import os
import re
from pathlib import Path
from typing import Any

import pytest

from faststudio import ConfigurationError
from faststudio._branding import build_branding, theme_css
from faststudio.theme import (
    _DARK_BACKGROUND,
    _DEFAULT_FONT_STACK,
    _LIGHT_BACKGROUND,
    _MAX_FAVICON_BYTES,
    _MAX_FONT_BYTES,
    _MAX_LOGO_BYTES,
    Theme,
    _contrast_ratio,
)
from tests import _theme_files as files

INDEX_CSS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "index.css"


# --------------------------------------------------------------------------- the class


def test_theme_is_keyword_only_and_frozen() -> None:
    with pytest.raises(TypeError):
        Theme("#3366ff")  # type: ignore[call-arg]  # keyword-only
    theme = Theme(primary="#3366ff")
    with pytest.raises(AttributeError):
        theme.primary = "#000000"  # type: ignore[misc]  # frozen
    with pytest.raises(AttributeError):
        del theme.primary  # frozen


def test_theme_signature_is_the_adr_one() -> None:
    import inspect  # noqa: PLC0415

    parameters = inspect.signature(Theme).parameters
    assert list(parameters) == [
        "primary",
        "primary_dark",
        "logo",
        "logo_dark",
        "favicon",
        "font_family",
        "font_file",
    ]
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in parameters.values())
    assert all(p.default is None for p in parameters.values())


def test_theme_fields_are_reported_keyword_only() -> None:
    """ADR-0030 §2 (finding 7): `dataclasses.fields()` agrees with `__init__`."""
    public = [f for f in dataclasses.fields(Theme) if not f.name.startswith("_")]
    assert [f.name for f in public] == [
        "primary",
        "primary_dark",
        "logo",
        "logo_dark",
        "favicon",
        "font_family",
        "font_file",
    ]
    assert all(f.kw_only for f in public)
    assert Theme.__match_args__ == ()


def test_theme_match_patterns_are_keyword_only() -> None:
    theme = Theme(primary="#3366ff")
    match theme:
        case Theme(primary="#3366ff", primary_dark=None):
            matched = True
        case _:  # pragma: no cover - the keyword pattern above matches
            matched = False
    assert matched
    # A positional sub-pattern no longer binds `primary`: with empty
    # `__match_args__`, Python refuses the pattern when it is tried.
    with pytest.raises(TypeError, match="0 positional sub-patterns"):
        _positional_primary(theme)


def _positional_primary(value: object) -> object:
    match value:
        case Theme(primary):  # type: ignore[misc]  # the point of the test
            return primary  # type: ignore[unreachable]  # mypy: no positional fields
        case _:  # pragma: no cover - never reached
            return None


def test_an_empty_theme_is_allowed() -> None:
    theme = Theme()
    assert theme.primary is None
    assert repr(theme) == "Theme()"


def test_repr_leaves_out_the_file_bytes(tmp_path: Path) -> None:
    logo = files.write(tmp_path, "logo.png", files.PNG)
    theme = Theme(primary="#36F", logo=logo)
    text = repr(theme)
    assert text == f"Theme(primary='#3366ff', logo={logo!r})"
    assert "PNG" not in text
    assert "\\x" not in text


# --------------------------------------------------------------------------- colors


@pytest.mark.parametrize(
    ("given", "stored"),
    [("#36f", "#3366ff"), ("#36F", "#3366ff"), ("#3366FF", "#3366ff"), ("#0055cc", "#0055cc")],
)
def test_colors_are_normalized(given: str, stored: str) -> None:
    assert Theme(primary=given).primary == stored


@pytest.mark.parametrize(
    "value",
    [
        "3366ff",
        "#3366f",
        "#3366ff0",
        "#33",
        "#3366ffff",  # alpha is not accepted
        "#gggggg",
        "#3366ff\n",
        " #3366ff",
        "red",
        "rgb(0, 0, 255)",
        "#3366ff; } body { display: none",
        "",
        "#\u0663\u0663\u0666",  # Arabic-Indic digits are not hex digits
    ],
)
def test_malformed_colors_are_refused(value: str) -> None:
    with pytest.raises(ConfigurationError, match=r"primary must be a color like '#3366ff'"):
        Theme(primary=value)


def test_a_color_must_be_a_string() -> None:
    with pytest.raises(ConfigurationError, match="primary_dark must be a color"):
        Theme(primary_dark=0x3366FF)  # type: ignore[arg-type]  # untyped callers


def test_the_foreground_is_black_or_white_whichever_contrasts_more() -> None:
    build = build_branding(Theme(primary="#3366ff", primary_dark="#ffcc00"))
    css = build.files[build.stylesheet or ""].body.decode()
    assert re.search(r":root:not\(\.dark\) \{[^}]*--fs-primary-foreground: #ffffff;", css)
    assert re.search(r"\.dark \{[^}]*--fs-primary-foreground: #000000;", css)


@pytest.mark.parametrize("value", ["#000000", "#757575", "#767676", "#ffffff", "#ff0000"])
def test_the_better_foreground_always_reaches_4_58(value: str) -> None:
    best = max(_contrast_ratio(value, "#000000"), _contrast_ratio(value, "#ffffff"))
    assert best >= 4.58


def test_contrast_ratio_matches_wcag() -> None:
    assert _contrast_ratio("#000000", "#ffffff") == pytest.approx(21.0)
    assert _contrast_ratio("#ffffff", "#000000") == pytest.approx(21.0)
    assert _contrast_ratio("#777777", "#777777") == pytest.approx(1.0)


def test_a_light_primary_with_poor_contrast_is_refused() -> None:
    with pytest.raises(ConfigurationError) as caught:
        Theme(primary="#757575")  # 4.49:1 against the light background
    message = str(caught.value)
    assert "4.49:1" in message
    assert "4.5:1" in message
    assert _LIGHT_BACKGROUND in message


def test_the_ratio_is_never_rounded_up_to_a_pass() -> None:
    # 4.491:1 must not read "4.50:1" in a refusal.
    with pytest.raises(ConfigurationError, match=r"4\.49:1"):
        Theme(primary="#757575")


def test_a_dark_primary_with_poor_contrast_is_refused_and_named() -> None:
    with pytest.raises(ConfigurationError) as caught:
        Theme(primary="#3366ff", primary_dark="#0055cc")  # 2.93:1 on the dark background
    message = str(caught.value)
    assert "primary_dark" in message
    assert "2.93:1" in message
    assert _DARK_BACKGROUND in message
    assert "lighter" in message


def test_a_light_brand_color_suggests_primary_dark_alone() -> None:
    """Yellow fails as a light-mode primary; the error points at primary_dark."""
    with pytest.raises(ConfigurationError, match="primary_dark"):
        Theme(primary="#ffcc00")
    assert Theme(primary_dark="#ffcc00").primary_dark == "#ffcc00"


def test_passing_colors_are_kept() -> None:
    theme = Theme(primary="#36f", primary_dark="#60a5fa")
    assert (theme.primary, theme.primary_dark) == ("#3366ff", "#60a5fa")


# --------------------------------------------------------------------------- backgrounds


def _oklch_to_hex(lightness: float, chroma: float, hue: float) -> str:
    """CSS Color 4 OKLCH -> sRGB, rounded to 8 bits per channel."""
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (
        4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
        -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
        -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_,
    )

    def encode(value: float) -> int:
        value = min(max(value, 0.0), 1.0)
        srgb = 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
        return round(srgb * 255)

    return "#" + "".join(f"{encode(value):02x}" for value in linear)


def _block(selector: str) -> str:
    css = INDEX_CSS.read_text(encoding="utf-8")
    found = re.search(rf"^{re.escape(selector)} \{{(.*?)^\}}", css, re.MULTILINE | re.DOTALL)
    assert found is not None, selector
    return found.group(1)


def _background(selector: str) -> str:
    found = re.search(r"--fs-background: oklch\(([\d.]+) ([\d.]+) ([\d.]+)\);", _block(selector))
    assert found is not None, selector
    return _oklch_to_hex(*(float(part) for part in found.groups()))


def test_the_oklch_conversion_is_right() -> None:
    assert _oklch_to_hex(1, 0, 0) == "#ffffff"
    assert _oklch_to_hex(0, 0, 0) == "#000000"
    assert _oklch_to_hex(0.627955, 0.257683, 29.2339) == "#ff0000"


def test_the_backgrounds_match_index_css() -> None:
    """The contrast checks use the SPA's own backgrounds (ADR-0026 §2)."""
    assert _background(":root") == _LIGHT_BACKGROUND
    assert _background(".dark") == _DARK_BACKGROUND


def test_the_default_font_stack_matches_index_css() -> None:
    found = re.search(r"--fs-font:\s*([^;]+);", _block(":root"))
    assert found is not None
    assert " ".join(found.group(1).split()) == _DEFAULT_FONT_STACK
    assert re.search(r"^body \{[^}]*font-family: var\(--fs-font\);", INDEX_CSS.read_text(), re.M)


# --------------------------------------------------------------------------- font


@pytest.mark.parametrize("name", ["Inter", "Source Sans 3", "IBM_Plex-Sans", "a", "A" * 64])
def test_font_families_that_are_allowed(name: str) -> None:
    assert Theme(font_family=name).font_family == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        " Inter",
        "-Inter",
        "Inter;",
        'Inter"',
        "Inter'",
        "Inter\\",
        "Inter, serif",
        "Inter\n",
        "A" * 65,
        "Ïnter",
        "Inter}",
    ],
)
def test_font_families_that_are_refused(name: str) -> None:
    with pytest.raises(ConfigurationError, match="font_family must be"):
        Theme(font_family=name)


def test_a_font_family_must_be_a_string() -> None:
    with pytest.raises(ConfigurationError, match="font_family must be"):
        Theme(font_family=1)  # type: ignore[arg-type]  # untyped callers


def test_a_font_file_needs_a_font_family(tmp_path: Path) -> None:
    font = files.write(tmp_path, "font.woff2", files.STATIC_FONT)
    with pytest.raises(ConfigurationError, match="font_file needs font_family"):
        Theme(font_file=font)


@pytest.mark.parametrize(
    ("data", "weight"),
    [
        (files.STATIC_FONT, "400"),
        (files.VARIABLE_FONT, "100 900"),
        (files.TAGGED_VARIABLE_FONT, "100 900"),
    ],
)
def test_a_variable_font_is_declared_with_a_weight_range(
    tmp_path: Path, data: bytes, weight: str
) -> None:
    font = files.write(tmp_path, "font.woff2", data)
    build = build_branding(Theme(font_family="Inter", font_file=font))
    css = build.files[build.stylesheet or ""].body.decode()
    assert f"font-weight: {weight};" in css


def test_the_glyf_transform_length_is_skipped(tmp_path: Path) -> None:
    """A transformed glyf (version 0) carries a transformLength before the next entry."""
    data = files.woff2(files.entry(files.GLYF, 300), files.entry(files.LOCA, 0), files.entry(47))
    font = files.write(tmp_path, "font.woff2", data)
    assert Theme(font_family="Inter", font_file=font)._font_weight == "100 900"


@pytest.mark.parametrize(
    "data",
    [
        b"wOFF" + files.STATIC_FONT[4:],  # WOFF 1
        b"\x00\x01\x00\x00" + b"\x00" * 60,  # a bare TrueType font
        files.STATIC_FONT[:40],  # cut inside the header
        files.woff2(tables=0),
        files.woff2(files.entry(files.NAME), tables=3)[:50],  # cut inside the directory
        files.woff2(b"\x05\x80\x01"),  # UIntBase128 with a leading zero
        files.woff2(b"\x05\xff\xff\xff\xff\x7f"),  # UIntBase128 longer than 5 bytes
        files.woff2(b"\x05\x90\x80\x80\x80\x00"),  # UIntBase128 beyond 32 bits
        files.woff2(b"\x05\x81\x80\x80\x80\x80\x01"),  # small, but more than 5 bytes
        files.woff2(b"\x3f" + b"fv")[: 48 + 3],  # a tag cut short
        b"",
    ],
)
def test_files_that_are_not_woff2_are_refused(tmp_path: Path, data: bytes) -> None:
    font = files.write(tmp_path, "font.woff2", data)
    with pytest.raises(ConfigurationError, match="font_file"):
        Theme(font_family="Inter", font_file=font)


# --------------------------------------------------------------------------- files


@pytest.mark.parametrize(
    ("data", "media_type", "extension"),
    [
        (files.PNG, "image/png", "png"),
        (files.JPEG, "image/jpeg", "jpg"),
        (files.WEBP, "image/webp", "webp"),
        (files.SVG, "image/svg+xml", "svg"),
        (b"\xef\xbb\xbf \n\t<?xml version='1.0'?><svg/>", "image/svg+xml", "svg"),
        (b"\r\n  <svg/>", "image/svg+xml", "svg"),
    ],
)
def test_logo_types_are_sniffed(
    tmp_path: Path, data: bytes, media_type: str, extension: str
) -> None:
    # The extension never matters: the content decides.
    logo = files.write(tmp_path, "logo.bin", data)
    build = build_branding(Theme(logo=logo))
    assert build.logo is not None
    assert build.logo.startswith("logo.")
    assert build.logo.endswith(f".{extension}")
    assert build.files[build.logo].media_type == media_type
    assert build.files[build.logo].body == data


@pytest.mark.parametrize(
    "data",
    [
        files.GIF,
        files.ICO,
        b"%PDF-1.7\n",
        b"<html><svg/></html>",
        b"<!-- x --><svg/>",
        b"\xff\xfe<\x00s\x00v\x00g\x00",  # UTF-16
        b"",
        b"x<svg/>",
    ],
)
def test_other_logo_types_are_refused(tmp_path: Path, data: bytes) -> None:
    logo = files.write(tmp_path, "logo.png", data)
    with pytest.raises(ConfigurationError, match="logo must be a PNG, JPEG, WebP or SVG"):
        Theme(logo=logo)


def test_a_gif_logo_names_the_reason(tmp_path: Path) -> None:
    logo = files.write(tmp_path, "logo.gif", files.GIF)
    with pytest.raises(ConfigurationError, match="GIF"):
        Theme(logo=logo)


@pytest.mark.parametrize(
    ("data", "media_type", "extension"),
    [(files.PNG, "image/png", "png"), (files.ICO, "image/x-icon", "ico")],
)
def test_favicon_types_are_sniffed(
    tmp_path: Path, data: bytes, media_type: str, extension: str
) -> None:
    favicon = files.write(tmp_path, "favicon.svg", data)
    build = build_branding(Theme(favicon=favicon))
    assert build.favicon is not None
    assert re.fullmatch(rf"favicon\.[0-9a-f]{{16}}\.{extension}", build.favicon)
    assert build.files[build.favicon].media_type == media_type


@pytest.mark.parametrize(
    "data", [files.SVG, files.JPEG, files.WEBP, files.GIF, b"\x00\x00\x02\x00"]
)
def test_other_favicon_types_are_refused(tmp_path: Path, data: bytes) -> None:
    favicon = files.write(tmp_path, "favicon.ico", data)
    with pytest.raises(ConfigurationError, match="favicon must be a PNG or ICO"):
        Theme(favicon=favicon)


@pytest.mark.parametrize(
    ("option", "data", "cap", "label"),
    [
        ("logo", files.PNG, _MAX_LOGO_BYTES, "512 KiB"),
        ("logo_dark", files.PNG, _MAX_LOGO_BYTES, "512 KiB"),
        ("favicon", files.ICO, _MAX_FAVICON_BYTES, "64 KiB"),
        ("font_file", files.STATIC_FONT, _MAX_FONT_BYTES, "1 MiB"),
    ],
)
def test_size_caps(tmp_path: Path, option: str, data: bytes, cap: int, label: str) -> None:
    extra: dict[str, Any] = {"font_family": "Inter"} if option == "font_file" else {}
    if option == "logo_dark":
        extra["logo"] = files.write(tmp_path, "light.png", files.PNG)
    extra[option] = files.write(tmp_path, "at-cap", data + b"\x00" * (cap - len(data)))
    Theme(**extra)
    extra[option] = files.write(tmp_path, "over-cap", data + b"\x00" * (cap - len(data) + 1))
    with pytest.raises(ConfigurationError, match=rf"{option} is larger than {label}:"):
        Theme(**extra)


def test_the_caps_are_the_adr_ones() -> None:
    assert (_MAX_LOGO_BYTES, _MAX_FAVICON_BYTES, _MAX_FONT_BYTES) == (
        512 * 1024,
        64 * 1024,
        1024 * 1024,
    )


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="logo must be a regular file"):
        Theme(logo=tmp_path / "missing.png")


def test_a_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="favicon must be a regular file"):
        Theme(favicon=tmp_path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "logo.png"
    os.mkfifo(fifo)
    with pytest.raises(ConfigurationError, match="logo must be a regular file"):
        Theme(logo=fifo)


def test_an_unreadable_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    logo = files.write(tmp_path, "logo.png", files.PNG)

    def refuse(path: Any, flags: int, mode: int = 0o777) -> int:
        del path, flags, mode
        raise PermissionError("denied")

    monkeypatch.setattr(os, "open", refuse)
    with pytest.raises(ConfigurationError, match="logo could not be read"):
        Theme(logo=logo)


def test_a_file_replaced_after_the_check_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regular-file check is repeated on the open descriptor (no check-then-use gap)."""
    real_is_file = Path.is_file
    monkeypatch.setattr(
        Path, "is_file", lambda self: self == Path(os.devnull) or real_is_file(self)
    )
    with pytest.raises(ConfigurationError, match="logo must be a regular file"):
        Theme(logo=Path(os.devnull))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
def test_a_fifo_swapped_in_after_the_check_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A FIFO with no writer would block a plain open(); O_NONBLOCK refuses it at once."""
    fifo = tmp_path / "logo.png"
    os.mkfifo(fifo)
    real_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: self == fifo or real_is_file(self))
    with pytest.raises(ConfigurationError, match="logo must be a regular file"):
        Theme(logo=fifo)


@pytest.mark.parametrize("option", ["logo", "logo_dark", "favicon", "font_file"])
def test_file_options_must_be_paths(tmp_path: Path, option: str) -> None:
    options: dict[str, Any] = {"font_family": "Inter"}
    options[option] = str(files.write(tmp_path, "logo.png", files.PNG))
    with pytest.raises(ConfigurationError, match=rf"{option} must be a pathlib\.Path"):
        Theme(**options)


def test_a_dark_logo_needs_a_logo(tmp_path: Path) -> None:
    dark = files.write(tmp_path, "dark.png", files.PNG)
    with pytest.raises(ConfigurationError, match="logo_dark needs logo"):
        Theme(logo_dark=dark)


def test_files_are_read_once_at_construction(tmp_path: Path) -> None:
    logo = files.write(tmp_path, "logo.png", files.PNG)
    theme = Theme(logo=logo)
    logo.write_bytes(files.JPEG)  # later changes do not matter
    build = build_branding(theme)
    assert build.logo is not None
    assert build.files[build.logo].body == files.PNG


# --------------------------------------------------------------------------- branding map


_NAME = re.compile(
    r"(theme|logo|logo-dark|favicon|font)\.[0-9a-f]{16}\.(css|png|jpg|webp|svg|ico|woff2)"
)


def test_every_name_carries_a_content_hash(tmp_path: Path) -> None:
    theme = Theme(
        primary="#3366ff",
        logo=files.write(tmp_path, "logo.png", files.PNG),
        logo_dark=files.write(tmp_path, "dark.svg", files.SVG),
        favicon=files.write(tmp_path, "favicon.ico", files.ICO),
        font_family="Inter",
        font_file=files.write(tmp_path, "inter.woff2", files.VARIABLE_FONT),
    )
    build = build_branding(theme)
    assert len(build.files) == 5
    assert all(_NAME.fullmatch(name) for name in build.files)
    assert build.logo_dark is not None
    assert build.logo_dark.startswith("logo-dark.")
    assert build.files[build.logo_dark].media_type == "image/svg+xml"
    font = next(name for name in build.files if name.startswith("font."))
    assert build.files[font].media_type == "font/woff2"
    assert build.stylesheet is not None
    assert build.files[build.stylesheet].media_type == "text/css"
    assert f'url("{font}") format("woff2")' in build.files[build.stylesheet].body.decode()


def test_names_change_with_the_content(tmp_path: Path) -> None:
    first = build_branding(Theme(logo=files.write(tmp_path, "a.png", files.PNG)))
    second = build_branding(Theme(logo=files.write(tmp_path, "b.png", files.PNG + b"\x01")))
    again = build_branding(Theme(logo=files.write(tmp_path, "c.png", files.PNG)))
    assert first.logo != second.logo
    assert first.logo == again.logo


def test_a_dark_logo_identical_to_the_logo_is_served_once(tmp_path: Path) -> None:
    logo = files.write(tmp_path, "logo.png", files.PNG)
    build = build_branding(Theme(logo=logo, logo_dark=files.write(tmp_path, "d.png", files.PNG)))
    assert build.logo_dark is None
    assert list(build.files) == [build.logo]


def test_a_theme_without_tokens_has_no_stylesheet(tmp_path: Path) -> None:
    build = build_branding(Theme(logo=files.write(tmp_path, "logo.png", files.PNG)))
    assert build.stylesheet is None
    assert build_branding(Theme()).files == {}


# --------------------------------------------------------------------------- stylesheet


def test_the_stylesheet_sets_only_the_adr_properties(tmp_path: Path) -> None:
    font = files.write(tmp_path, "inter.woff2", files.STATIC_FONT)
    theme = Theme(primary="#3366ff", primary_dark="#60a5fa", font_family="Inter", font_file=font)
    css = theme_css(theme, font_name="font.0123456789abcdef.woff2")
    properties = set(re.findall(r"(--[\w-]+):", css))
    assert properties == {"--fs-primary", "--fs-primary-foreground", "--fs-ring", "--fs-font"}
    assert css == (
        ":root {\n"
        f'  --fs-font: "Inter", {_DEFAULT_FONT_STACK};\n'
        "}\n"
        ":root:not(.dark) {\n"
        "  --fs-primary: #3366ff;\n"
        "  --fs-primary-foreground: #ffffff;\n"
        "  --fs-ring: #3366ff;\n"
        "}\n"
        ".dark {\n"
        "  --fs-primary: #60a5fa;\n"
        "  --fs-primary-foreground: #000000;\n"
        "  --fs-ring: #60a5fa;\n"
        "}\n"
        "@font-face {\n"
        '  font-family: "Inter";\n'
        '  src: url("font.0123456789abcdef.woff2") format("woff2");\n'
        "  font-style: normal;\n"
        "  font-weight: 400;\n"
        "  font-display: swap;\n"
        "}\n"
    )


def test_without_primary_dark_the_dark_tokens_are_untouched() -> None:
    """`:root` alone would beat the bundle's `.dark` (same specificity, later rule)."""
    css = theme_css(Theme(primary="#3366ff"), font_name=None)
    assert ".dark {" not in css
    assert ":root:not(.dark) {" in css
    assert "--fs-font" not in css


def test_a_font_family_alone_has_no_font_face() -> None:
    css = theme_css(Theme(font_family="Segoe UI"), font_name=None)
    assert css == f':root {{\n  --fs-font: "Segoe UI", {_DEFAULT_FONT_STACK};\n}}\n'


def test_primary_dark_alone_sets_only_dark_tokens() -> None:
    css = theme_css(Theme(primary_dark="#ffcc00"), font_name=None)
    assert css.startswith(".dark {\n  --fs-primary: #ffcc00;")
    assert ":root" not in css


def test_replace_validates_the_new_options_again() -> None:
    theme = Theme(primary="#1d4ed8")
    changed = dataclasses.replace(theme, primary="#0F766E")
    assert changed.primary == "#0f766e"
    with pytest.raises(ConfigurationError, match="contrast"):
        dataclasses.replace(theme, primary="#ffff00")
