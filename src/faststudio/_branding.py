"""The branding files of a `Theme`, built once at startup (ADR-0026 §3-4; private).

Every file gets a content-hashed name such as ``logo.<16 hex>.png``; the
route serves exactly these names and nothing else.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from faststudio.theme import _DEFAULT_FONT_STACK, Theme, _Asset, _foreground

#: Branding files live under `{admin_root}/branding/`.
BRANDING_PATH = "branding"
_HASH_LENGTH = 16


@dataclass(frozen=True, slots=True)
class BrandingFile:
    """One served file: its bytes and media type."""

    body: bytes
    media_type: str

    @property
    def etag(self) -> str:
        """A strong validator: the bytes never change while the app runs."""
        return f'"{hashlib.sha256(self.body).hexdigest()[:_HASH_LENGTH]}"'


@dataclass(frozen=True, slots=True)
class Branding:
    """The fixed map of served names, and the names the shell refers to."""

    files: Mapping[str, BrandingFile]
    stylesheet: str | None
    favicon: str | None
    logo: str | None
    logo_dark: str | None


def build_branding(theme: Theme) -> Branding:
    """Build the served files of `theme`: logos, favicon, font and `theme.css`."""
    files: dict[str, BrandingFile] = {}

    def add(stem: str, data: bytes, media_type: str, extension: str) -> str:
        digest = hashlib.sha256(data).hexdigest()[:_HASH_LENGTH]
        name = f"{stem}.{digest}.{extension}"
        files[name] = BrandingFile(body=data, media_type=media_type)
        return name

    def add_asset(stem: str, asset: _Asset | None) -> str | None:
        return None if asset is None else add(stem, asset.data, asset.media_type, asset.extension)

    logo = add_asset("logo", theme._logo)
    dark = theme._logo_dark
    # `Theme` refuses logo_dark without logo. An identical dark logo is the logo:
    # one file, and no dark URL (the SPA shows the logo in both modes).
    same = dark is not None and dark == theme._logo
    logo_dark = add_asset("logo-dark", None if same else dark)
    favicon = add_asset("favicon", theme._favicon)
    font = add_asset("font", theme._font)
    css = theme_css(theme, font_name=font)
    stylesheet = add("theme", css.encode(), "text/css", "css") if css else None
    return Branding(
        files=MappingProxyType(files),
        stylesheet=stylesheet,
        favicon=favicon,
        logo=logo,
        logo_dark=logo_dark,
    )


def theme_css(theme: Theme, *, font_name: str | None) -> str:
    """Return the theme stylesheet: only the primary, ring and font tokens (ADR-0026 §4).

    Every value was validated by `Theme` (colors are `#rrggbb`, the family
    name has no quote, backslash or punctuation), so nothing can be injected.

    The light colors go under `:root:not(.dark)`: the SPA toggles `.dark` on
    the root element, and a plain `:root` rule, loaded after the bundle with
    the same specificity, would also replace the dark tokens.
    """
    blocks: list[str] = []
    if theme.font_family is not None:
        blocks.append(f':root {{\n  --fs-font: "{theme.font_family}", {_DEFAULT_FONT_STACK};\n}}\n')
    if theme.primary is not None:
        blocks.append(_primary_block(":root:not(.dark)", theme.primary))
    if theme.primary_dark is not None:
        blocks.append(_primary_block(".dark", theme.primary_dark))
    if font_name is not None:
        blocks.append(
            "@font-face {\n"
            f'  font-family: "{theme.font_family}";\n'
            f'  src: url("{font_name}") format("woff2");\n'
            "  font-style: normal;\n"
            f"  font-weight: {theme._font_weight};\n"
            "  font-display: swap;\n"
            "}\n"
        )
    return "".join(blocks)


def _primary_block(selector: str, color: str) -> str:
    return (
        f"{selector} {{\n"
        f"  --fs-primary: {color};\n"
        f"  --fs-primary-foreground: {_foreground(color)};\n"
        f"  --fs-ring: {color};\n"
        "}\n"
    )
