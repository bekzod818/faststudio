# ADR-0026: Theming (colors, logo, favicon, font)

- Status: Accepted (2026-12-15, maintainer approval of PR #82, after the
  M50 architect review, docs/plans/v0.6.md §8)
- Date: 2026-12-15
- Builds on: ADR-0002, ADR-0005, ADR-0006, ADR-0023.
- Amends: ADR-0023 §9, for host-configured branding files only (SVG
  logos; see §3).
- Plan: docs/plans/v0.6.md
- Amended: 2026-12-17 (maintainer approval, M54, PR #86): §4 selectors
  (`:root:not(.dark)` for the light primary; `.dark` only with
  `primary_dark`; `--fs-font` under `:root`), `theme.css` omitted when
  empty, and `logo_dark_url` null when the dark logo is identical (§5).

## Context

Hosts can set the admin `title` and nothing else about its look. They ask
for four things:
- their brand color;
- a logo on the login page and in the header;
- a favicon;
- their font.

The SPA already takes its colors from `--fs-*` CSS custom properties
(`frontend/src/index.css`), with a light set and a `.dark` set.

The CSP is strict and must not change:

```
style-src 'self'; img-src 'self' data:; font-src 'self'
```

That rules out:
- inline `<style>`;
- `style` attributes generated from host input;
- fonts or logos from other origins.

## Decision

### 1. Public API

A new public module `faststudio.theme` (`__all__ = ["Theme"]`) is pinned
in `FROZEN_MODULES`. Like `Upload`, `Metric` and the other configuration
objects, `Theme` is not re-exported from `faststudio`. It is a frozen,
keyword-only class:

```python
Theme(
    *,
    primary: str | None = None,        # "#rgb" or "#rrggbb", light mode
    primary_dark: str | None = None,   # dark mode; None keeps the built-in dark tokens
    logo: Path | None = None,
    logo_dark: Path | None = None,     # defaults to logo
    favicon: Path | None = None,
    font_family: str | None = None,
    font_file: Path | None = None,     # one WOFF2 for font_family
)
```

`Admin(theme: Theme | None = None)` is a new keyword argument. The default
`None` keeps the v0.5 look. The only exception is the reserved `branding`
path (§3).

### 2. Validation

`Theme.__init__` checks everything and reads the files. A `Theme` is then
self-contained and immutable, and its `repr` leaves out the file bytes. A
failure raises `ConfigurationError`.

**Colors**

- A color must match `^#(?:[0-9a-fA-F]{3}){1,2}$`. It is stored
  normalized as lowercase `#rrggbb`. No other CSS syntax is accepted, so
  nothing can be injected.
- The text color on the primary (`--fs-primary-foreground`) is black or
  white, whichever contrasts more. The better of the two always reaches
  at least 4.58:1.
- The primary is also used as text (links and the link button variant),
  so it needs WCAG 1.4.3 contrast of at least 4.5:1:
  - `primary` against the light background;
  - `primary_dark` against the dark background.
- The two backgrounds are sRGB constants in Python. A unit test checks
  that they match `index.css`.
- An error message names the ratio. A dark-mode failure suggests
  `primary_dark`.
- `primary_dark=None` keeps FastStudio's built-in dark tokens. A brand
  color dark enough for the light background seldom passes on the dark
  one.

**Font**

- `font_family` must match `^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$`. It is
  emitted quoted, before the default system stack.
- `font_file` without `font_family` is an error.
- The WOFF2 table directory is not compressed, so an `fvar` table can be
  detected without Brotli. A file with `fvar` (a variable font) is
  declared `font-weight: 100 900`. Otherwise it is declared
  `font-weight: 400`, and the browser synthesizes bold.
- Several weight and style files can come later through an additive
  mapping. Reading their descriptors from WOFF2 would need Brotli, a new
  dependency.

**Files**

- Each file must be a regular file. It is read once, through
  `Path.open("rb")`.
- Size caps:
  - logo: 512 KiB each;
  - favicon: 64 KiB;
  - font: 1 MiB.
- The type comes from the content, never the extension:
  - Logo: PNG, JPEG or WebP, via `_files.sniff_raster`, whose GIF result
    is refused. SVG is also accepted: after whitespace and an optional
    BOM, the file starts with `<?xml` or `<svg`.
  - Favicon: PNG or ICO (`00 00 01 00`).
  - Font: WOFF2 (`wOF2`).

### 3. Serving

There is one public, read-only route on the admin sub-app:

```
GET {base_url}/branding/{name}
```

**Lookup**

- `name` must exactly match a key in a fixed map built at startup.
  Anything else is a `404`.
- Every name carries a content hash, for example `theme.3fa2c1d0.css`,
  `logo.9b1e44aa.png` or `font.77c0d2e1.woff2`.

**Headers**

The route marks the request only on a hit, using a new branding mark next
to ADR-0023's download mark. It never sets these headers itself.
`SecurityHeadersMiddleware` applies:
- `DOWNLOAD_CSP`;
- the same immutable `Cache-Control` as `/assets`, for 200, 206 and 304
  only (public, content-hashed data). A `404` stays `no-store`;
- `X-Content-Type-Options: nosniff`, with the sniffed content type.

**No cookies**

Branding responses never set cookies. The CSRF middleware skips token
issuance on `/branding/` as it already does on `/assets/`. One private
predicate, `_is_public_static(relative)`, is shared by `csrf.py` and
`headers.py`. Without it, a stateless first visit would get a per-user
`Set-Cookie` on a publicly cacheable response.

**SVG (amends ADR-0023 §9)**

ADR-0023 serves no SVG inline. Branding files are configured by the host,
not uploaded by admins, so an SVG logo is allowed:
- it is shown only as an `<img>`, where scripts never run;
- the sandbox CSP covers a direct visit.

A Playwright test checks that an SVG logo using a `style=` attribute and a
`<style>` element renders in Chromium, the only Playwright project today.
Firefox is the engine most likely to apply the CSP to SVG images, so if a
Firefox project is added, the same check runs there. The docs recommend
presentation attributes, in case some engines apply the CSP to SVG
images.

**Public access**

The route needs no session, because the login page is branded. It serves
only what the host configured at startup. The route enumeration test is
extended to walk every sub-app route, not only `/api/`. With a theme
configured, the only routes that answer without a session are
`POST /api/v1/auth/login` and `GET /branding/{name}`, an explicit
allowlist.

**Reserved path**

`branding` joins `_RESERVED` in `_spa.py`, whether or not a theme is set:
- With `theme=None` the route is not registered, so every `/branding/...`
  path is a `404`.
- v0.5 served the shell there, and the client router then showed its
  own 404 page.

This is the one visible change for apps that opt into nothing. It is
documented in the upgrade guide and asserted by the compat test.

### 4. Stylesheet and head

`theme.css` is generated at startup from the validated values. It sets
only these properties:
- `--fs-primary`, `--fs-primary-foreground` and `--fs-ring` (which follows
  the primary): for `primary` under `:root:not(.dark)`, for `primary_dark`
  under `.dark`;
- `--fs-font` under `:root` (both modes);
- one `@font-face` with `font-display: swap`, when a font is set.

The SPA puts the `.dark` class on the root element (`<html>`), so `:root`
and `.dark` match the same element with equal specificity, and `theme.css`
loads after the bundle. A plain `:root` rule would therefore also replace
the built-in dark tokens, shipping `primary` in dark mode without the dark
contrast check. `:root:not(.dark)` limits `primary` to light mode, so
`primary_dark=None` really keeps the built-in dark tokens (§2). The dark
class must stay on the root element; a test pins the selectors.

A theme that sets no color and no font has no `theme.css` and no
stylesheet link (for example, a logo-only theme).

`index.css` gains a `--fs-font` token. It defaults to the current system
stack and is used on `body`.

**Order matters.** With equal specificity the later rule wins, and the
template's head marker comes before the bundle's stylesheet. So
`render_index` inserts two links immediately before `</head>`, after the
bundle's stylesheet:
- `<link rel="stylesheet" href="./branding/theme.<hash>.css">`;
- `<link rel="icon" href="./branding/favicon.<hash>.<ext>">`, when a
  favicon is set.

`validate_template` requires exactly one `</head>`. A test asserts that
the theme link comes after every `./assets/*.css` link. No inline style is
used, and the CSP is unchanged.

### 5. Contract and UI

`SpaConfig` gains two optional fields, `logo_url` and `logo_dark_url`, of
type `str | None`, default `None`. They are absolute app paths
(`{admin_root}/branding/…`), so they pass `isAppPath` in
`frontend/src/lib/config.ts`.

The logo is shown in two places: the layout header (`Layout.tsx`) and the
login card (`LoginPage.tsx`).
- Its `alt` is the admin title.
- Its height is fixed and its width automatic.
- `logo_dark_url` is used while the dark class is active. It is `null`
  when `logo_dark` is unset or byte-identical to `logo`; the SPA then
  shows `logo_url` in both modes.
- In the header, the title text stays next to the logo. On the login
  page, the title stays the heading.

## Consequences

- Hosts can brand the admin without writing CSS or JavaScript, under the
  same CSP.
- This is the first public route other than login. It serves only static
  data the host configured, and the extended route enumeration test
  covers it.
- A host color with poor contrast stops startup, rather than shipping an
  unreadable UI.
- `/branding/...` paths become `404` for every app, which is a documented
  and negligible change.

## Alternatives considered

- **Arbitrary host CSS (`Theme(css=...)`).** Rejected. It would allow CSS
  injection and layouts that break with later releases. Tokens are the
  stable surface.
- **Inline `<style>` with a nonce, or `style` attributes.** Rejected. Both
  change the CSP.
- **Files from the host's static mount.** Rejected. The paths depend on
  the host, may be on another origin (which the CSP blocks), and would not
  be checked.
- **The logo as a `data:` URL in `SpaConfig`.** Rejected. It makes every
  shell heavier and cannot be cached. The hashed route is cached once.
- **Full palette control.** Deferred. The primary color covers the common
  need, and each extra token would need its own contrast rule.
- **Several font files in v0.6.** Deferred. Without per-file descriptors
  the last file would win, and reading descriptors needs Brotli.
