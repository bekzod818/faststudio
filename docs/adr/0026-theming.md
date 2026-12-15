# ADR-0026: Theming (colors, logo, favicon, fonts)

- Status: Proposed (2026-12-15, M50)
- Date: 2026-12-15
- Builds on: ADR-0002, ADR-0005, ADR-0006, ADR-0023.
  Plan: docs/plans/v0.6.md

## Context

Hosts can set the admin `title` and nothing else about its look. They ask
for their brand color, a logo on the login page and in the header, a
favicon and their font.

The SPA already draws its colors from `--fs-*` CSS custom properties
(`frontend/src/index.css`), with a light set and a `.dark` set.

The CSP is strict and must not change:

```
style-src 'self'; img-src 'self' data:; font-src 'self'
```

That rules out inline `<style>` elements, `style` attributes generated from
host input, and fonts or logos from other origins.

## Decision

### 1. Public API

The new public module `faststudio.theme` exports a frozen, keyword-only
class `Theme`, which is also exported from `faststudio`:

```python
Theme(
    *,
    primary: str | None = None,        # "#rgb" or "#rrggbb", light mode
    primary_dark: str | None = None,   # dark mode; defaults to primary
    logo: Path | None = None,
    logo_dark: Path | None = None,     # defaults to logo
    favicon: Path | None = None,
    font_family: str | None = None,
    font_files: Sequence[Path] = (),   # WOFF2 files for font_family
)
```

`Admin(theme: Theme | None = None)` is a new keyword argument. `None`, the
default, keeps the v0.5 look and output byte for byte.

### 2. Validation

Everything is checked once, in `Theme.__init__` and in the `Admin`
constructor (file reads). A failure is a `ConfigurationError`.

**Colors.**
- A color must match `^#(?:[0-9a-fA-F]{3}){1,2}$`. It is stored
  normalized as lowercase `#rrggbb`.
- No other CSS syntax is accepted, so no CSS can be injected.
- The text color on the primary color (`--fs-primary-foreground`) is
  black or white, whichever has the higher WCAG contrast.
- `primary` must have at least 3:1 contrast against the light background,
  and `primary_dark` against the dark background (WCAG 1.4.11, non-text
  contrast). Otherwise startup fails, and the message names the ratio.

**Font family.**
- It must match `^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$`.
- It is emitted quoted, followed by the default system stack.
- `font_files` without `font_family` is an error.

**Files.**
- Each file is read once at construction, through `Path.open("rb")`; it
  must be a regular file.
- Size caps are 512 KiB for a logo, 64 KiB for the favicon, 1 MiB per
  font file, and at most 8 font files.
- The type comes from the content, not the extension:
  - logos are PNG, JPEG or WebP (`_files.sniff_raster`), or SVG (an XML
    or `<svg` start after whitespace and an optional BOM);
  - the favicon is PNG or ICO (`00 00 01 00`);
  - fonts are WOFF2 (`wOF2`).

### 3. Serving

One public, read-only route is added to the admin sub-app:

```
GET {base_url}/branding/{name}
```

- **The route table.** `name` is looked up in a fixed map built at
  startup. The route takes no path input beyond that exact match, and any
  other name returns `404`.
- **Names.** Every name carries a content hash, for example
  `theme.3fa2c1d0.css`, `logo.9b1e44aa.png` or `font-0.77c0d2e1.woff2`.
- **Caching and security headers.** The route marks the request with a
  new branding mark, next to the download mark from ADR-0023 §9.
  `SecurityHeadersMiddleware` then applies:
  - `DOWNLOAD_CSP`. An SVG logo is safe as an `<img>`, because images
    run no script, and the sandbox covers a direct visit.
  - The same immutable `Cache-Control` as `/assets`, not the download's
    private cache. This is safe because branding files are public and
    content-hashed.
  - `X-Content-Type-Options: nosniff`.

  The route never sets these headers itself (the ADR-0023 rule). The
  content type comes from the sniffed type.
- **Public access.** The route needs no session, because the login page
  is branded. It serves only what the host configured at startup. It is
  added to the route enumeration test's short list of unauthenticated
  routes, next to login and logout.
- **The SPA fallback.** `branding` joins `_RESERVED` in `_spa.py`, so
  the fallback never serves the shell there.
- **No theme.** With `theme=None` the route is not registered, and
  `/branding/...` falls through to the SPA fallback exactly as in v0.5.

### 4. Stylesheet and head

**`theme.css`.** It is generated at startup from the validated values. It
sets only these properties, under `:root` and `.dark`:
- `--fs-primary`;
- `--fs-primary-foreground`;
- `--fs-ring`, which follows the primary color;
- `--fs-font`;
- an `@font-face` rule for each font file, using `font-display: swap`.

**The SPA.** `index.css` gains a `--fs-font` token, which defaults to the
current system stack and is used on `body`. The stylesheet is loaded
after the bundle's CSS, so its values take effect.

**`render_index`.** At the head marker it adds:
- `<link rel="stylesheet" href="./branding/theme.<hash>.css">`;
- if a favicon is set, `<link rel="icon" href="./branding/favicon.<hash>.<ext>">`.

There is no inline style, and the CSP is unchanged.

### 5. Contract and UI

`SpaConfig` gains two optional fields: `logo_url` and `logo_dark_url`,
both `str | None` and `None` by default.

The logo appears in the layout header (`Layout.tsx`) and on the login card
(`LoginPage.tsx`):
- The image's `alt` is the admin title.
- Its height is fixed; its width is automatic.
- `logo_dark_url` is used when the dark class is active.
- The title text stays next to the logo in the header, and the login page
  keeps the title as its heading, so nothing changes for screen readers.

## Consequences

- Hosts can brand the admin without writing CSS or JavaScript, under the
  same CSP.
- The first public route other than login and logout appears. It serves
  only static data the host configured, and it is covered by the route
  enumeration test.
- A host color that fails the contrast check stops startup rather than
  shipping an unreadable UI.

## Alternatives considered

- **Arbitrary host CSS (`Theme(css=...)`).** Rejected: it opens the door
  to CSS injection and to layouts that break in later releases. Tokens
  are the stable surface.
- **An inline `<style>` with a nonce, or a `style` attribute.** Rejected:
  either would change the CSP.
- **Serving files from the host's static mount.** Rejected: the paths
  depend on the host, may sit on another origin (blocked by the CSP), and
  would not be checked.
- **Logo as a `data:` URL in `SpaConfig`.** Rejected: it would make every
  shell larger and defeat caching. The hashed route is cached once.
- **Full palette control (all `--fs-*` tokens).** Deferred: the primary
  color covers the common need. More tokens can be added later, each with
  its own contrast rule.
