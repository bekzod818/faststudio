# Theming

A theme gives the admin your brand: a primary color for light and dark
mode, a logo in the header and on the login page, a favicon and a font. You
describe it in Python with `faststudio.theme.Theme`; FastStudio checks it at
startup and serves its files itself, under the admin's strict Content
Security Policy. There is no custom CSS or JavaScript. The design is in
[ADR-0026](adr/0026-theming.md).

Without `Admin(theme=...)` the admin looks as before.

## Configure a theme

```python
from pathlib import Path

from faststudio import Admin, ModelUserBackend
from faststudio.theme import Theme

BRANDING = Path(__file__).parent / "branding"

admin = Admin(
    app,
    engine=engine,
    auth_backend=ModelUserBackend(User),
    title="Acme",
    theme=Theme(
        primary="#0f766e",
        primary_dark="#2dd4bf",
        logo=BRANDING / "logo.svg",
        logo_dark=BRANDING / "logo-dark.svg",
        favicon=BRANDING / "favicon.png",
        font_family="Inter",
        font_file=BRANDING / "Inter.woff2",
    ),
)
```

Every argument is keyword-only and optional; leave one out to keep
FastStudio's own. `Theme` is immutable, and is not re-exported from
`faststudio`: import it from `faststudio.theme`.

| Option | Type | Rules |
|---|---|---|
| `primary` | `str \| None` | The primary color in light mode, `"#rgb"` or `"#rrggbb"`. Needs a contrast of at least 4.5:1 against the light background `#fcfcfc`. |
| `primary_dark` | `str \| None` | The primary color in dark mode, same syntax. Needs 4.5:1 against the dark background `#0a0d14`. `None` keeps FastStudio's dark colors. |
| `logo` | `Path \| None` | PNG, JPEG, WebP or SVG, at most 512 KiB. Shown in the header and on the login page. |
| `logo_dark` | `Path \| None` | The logo in dark mode, same rules. Needs `logo`. Without it, `logo` is shown in both modes. |
| `favicon` | `Path \| None` | PNG or ICO, at most 64 KiB. |
| `font_family` | `str \| None` | The font's family name: 1 to 64 ASCII letters, digits, spaces, `_` or `-`, starting with a letter or digit. |
| `font_file` | `Path \| None` | One WOFF2 file of at most 1 MiB for `font_family`. Needs `font_family`. |

Any invalid value raises `ConfigurationError` when the `Theme` is created,
so a broken theme stops startup instead of shipping a broken page.
`Admin(theme=...)` accepts only a `Theme` (or `None`).

### Colors

- Only `#rgb` and `#rrggbb` hex colors are accepted, in either case; they
  are stored as lowercase `#rrggbb` (`"#36F"` becomes `"#3366ff"`). Names,
  `rgb()` and other CSS syntax are refused.
- The primary color is also used as text (links and link-style buttons), so
  it needs the WCAG AA contrast of 4.5:1 against the background of its mode.
  The error names the measured ratio, never rounded up to a pass.
- Light brand colors seldom pass on the light background, and dark ones
  seldom on the dark background. Set each mode's color on its own: a dark
  teal as `primary` and a light teal as `primary_dark`, for example. A light
  brand color can be `primary_dark` alone, with `primary` unset.
- `primary` applies to light mode only. Without `primary_dark`, dark mode
  keeps FastStudio's own primary.
- The text on primary buttons is black or white, whichever contrasts more
  with your color (always at least 4.58:1). The focus ring follows the
  primary.

The rest of the palette (backgrounds, borders, destructive red) is fixed.

### Files

- Each file must be a `pathlib.Path` to a regular file; a `str` is refused.
  A relative path is resolved against the process's working directory, so
  build paths from your module (`Path(__file__).parent / "branding"`), as
  above.
- The type comes from the file's content, never its name or extension:
  - logos: PNG, JPEG, WebP, or SVG (a file that starts with `<?xml` or
    `<svg`, after an optional byte order mark and whitespace). GIF is
    refused.
  - favicon: PNG or ICO.
  - font: WOFF2 with a well-formed table directory.
- Size caps: 512 KiB per logo, 64 KiB for the favicon, 1 MiB for the font.
- Each file is read once, when the `Theme` is created, and served from
  memory. Restart the app to pick up a changed file.

### Font

- `font_family` is placed before FastStudio's system font stack, so the
  system fonts still cover anything your font lacks.
- With `font_file`, FastStudio declares the font with `@font-face` and
  `font-display: swap` (text shows in a fallback font until the file
  loads). A variable font (one with an `fvar` table) is declared for
  weights 100 to 900; any other font is declared as weight 400, and the
  browser synthesizes bold. One file per theme: several weights or styles
  in separate files are not supported.
- `font_family` without `font_file` uses a font of that name only where it
  is installed on the user's device. Fonts from other origins (a font CDN)
  are blocked by the admin's CSP.
- **Licensing:** serving a font file publishes it to everyone who can reach
  the admin's address. Make sure your font license allows you to self-host
  and serve it as a web font.

## What the theme changes

### The stylesheet

At startup FastStudio generates `theme.css` from the checked values. It sets
only these CSS custom properties, plus one `@font-face`:

| Selector | Properties | When |
|---|---|---|
| `:root` | `--fs-font` | `font_family` is set |
| `:root:not(.dark)` | `--fs-primary`, `--fs-primary-foreground`, `--fs-ring` | `primary` is set (light mode) |
| `.dark` | `--fs-primary`, `--fs-primary-foreground`, `--fs-ring` | `primary_dark` is set (dark mode) |

The page links it after the admin's own stylesheet, so its values win. A
theme with no color and no font (a logo-only theme, for example) has no
`theme.css` and no stylesheet link.

### The logo

The logo is shown before the admin title in the sidebar's home link and in
the login heading, at a fixed height (32 px in the header, 40 px on the
login page) and at most 192 px wide, keeping its proportions. Make it wide
rather than tall; a wordmark works well.

- **Accessibility.** The logo's `alt` text is the admin title (in the
  chosen language, see [i18n.md](i18n.md)), and the visible title next to
  it is hidden from screen readers, so the link and the heading are
  announced once, by the title.
- **Dark mode.** `logo_dark` is shown while the dark theme is active. When
  it is not set, or its bytes are identical to `logo`, the logo is shown in
  both modes.
- **Failures.** A logo that fails to load is hidden, and the title is shown
  alone.

Without a logo the header and the login page are unchanged.

### The favicon

With `favicon`, the page gets a `<link rel="icon">` to it. A PNG of 32×32
or 48×48 pixels is a good choice; ICO files may hold several sizes.

### Where the files are served

The files are served by the admin itself at

```
GET {base_url}/branding/{name}
```

- **Names carry a content hash**, such as `logo.<16 hex digits>.svg`,
  `theme.<hash>.css` or `font.<hash>.woff2`. Only the names built at startup
  exist; any other name is a `404`. Changing a file changes its name, so
  browsers never see a stale copy.
- **Public.** The login page is branded, so these files answer without a
  session, like login and the admin page with its bundled files (`/assets/`
  and any top-level files of the build). Every other route needs a
  session. The route serves nothing but the files you configured.
- **Cached.** Responses are `Cache-Control: public, max-age=31536000,
  immutable`, like the admin's own assets, with an `ETag` (`304` on
  revalidation). A `404` is never cached.
- **Locked down.** Each file is sent with its detected content type,
  `X-Content-Type-Options: nosniff` and the sandboxing CSP of file
  downloads (`sandbox; default-src 'none'; ...`). Branding responses never
  set cookies and never vary by language.

The page refers to the files by relative links, and the SPA gets the logo
URLs in its configuration, so the theme works under any `base_url` and
behind a proxy prefix.

`{base_url}/branding/` is reserved in every app: without a theme, every
path under it is a `404` (before 0.6 these paths served the admin page; see
[upgrading.md](upgrading.md#05x--06)).

## SVG logos

SVG logos are allowed because you configure them; uploads through the
admin never serve SVG. A logo is shown only as an `<img>`, where scripts
never run, and a direct visit gets the sandboxing CSP.

- **Prefer presentation attributes** (`fill="#0f766e"`, `stroke="..."`) to
  a `<style>` element or `style="..."` attributes. The files are served
  with a CSP that allows no styles, and some browsers may apply it inside
  SVG images too; attributes render everywhere.
- **No scripts, external references or embedded fonts.** They would not run
  or load in an `<img>`, and the logo would render incomplete. Convert text
  to paths.
- Give the SVG a `viewBox` so it scales to the fixed height.
- Optimize it (512 KiB is the cap, a few KiB is typical).

## A complete example

[`examples/basic`](https://github.com/bekzod818/faststudio/blob/main/examples/basic/README.md) has a theme:

```python
from pathlib import Path

from faststudio import Admin, ModelUserBackend
from faststudio.theme import Theme

BRANDING = Path(__file__).parent / "branding"


def theme() -> Theme:
    return Theme(
        primary="#0f766e",  # 5.33:1 on the light background
        primary_dark="#2dd4bf",  # 10.44:1 on the dark background
        logo=BRANDING / "logo.svg",
        logo_dark=BRANDING / "logo-dark.svg",
        favicon=BRANDING / "favicon.png",
    )


admin = Admin(app, session_maker=session_maker, auth_backend=ModelUserBackend(User), theme=theme())
```

Its logos are SVG files that use `fill="..."` attributes, and no font is
set, so the system font stays. The generated `theme.css` is:

```css
:root:not(.dark) {
  --fs-primary: #0f766e;
  --fs-primary-foreground: #ffffff;
  --fs-ring: #0f766e;
}
.dark {
  --fs-primary: #2dd4bf;
  --fs-primary-foreground: #000000;
  --fs-ring: #2dd4bf;
}
```

## Troubleshooting

Startup fails with `ConfigurationError` and one of these messages (paths
and values are yours):

| Message | Fix |
|---|---|
| `Theme: primary #2dd4bf has a contrast ratio of 1.81:1 against the light background #fcfcfc; links and text in that color need at least 4.5:1. Choose a darker primary; for a light brand color, set it as primary_dark (dark mode) and leave primary unset.` | Use a darker shade for light mode, or move the color to `primary_dark`. |
| `Theme: primary_dark #0f766e has a contrast ratio of 3.55:1 against the dark background #0a0d14; links and text in that color need at least 4.5:1. Choose a lighter primary_dark.` | Use a lighter shade for dark mode, or leave `primary_dark` unset to keep FastStudio's. |
| `Theme: primary must be a color like '#3366ff' or '#36f', got 'blue'.` | Write the color as hex. |
| `Theme: font_family must be 1 to 64 ASCII letters, digits, spaces, '_' or '-', starting with a letter or digit, got 'Inter;x'.` | Use the plain family name, without quotes or fallbacks. |
| `Theme: logo must be a pathlib.Path, got str.` | Pass `Path("...")`, not a string. |
| `Theme: logo must be a regular file: /srv/app/branding/logo.svg.` | The file does not exist (check the working directory for relative paths) or is a directory. |
| `Theme: logo must be a PNG, JPEG, WebP or SVG file; GIF is not accepted: ...` | Convert the logo to PNG or SVG. |
| `Theme: logo must be a PNG, JPEG, WebP or SVG file: ...` | The content is none of these (an SVG must start with `<?xml` or `<svg`). |
| `Theme: logo is larger than 512 KiB: ...` | Optimize the file. The favicon cap is 64 KiB and the font cap 1 MiB. |
| `Theme: favicon must be a PNG or ICO file: ...` | Convert the favicon. |
| `Theme: font_file must be a WOFF2 font: ...` | Convert TTF or OTF to WOFF2. |
| `Theme: logo_dark needs logo (the light-mode logo).` | Set `logo` too. |
| `Theme: font_file needs font_family (the name the font is declared with).` | Set `font_family`. |
| `Theme: logo could not be read: /srv/app/branding/logo.svg (PermissionError).` | Check the file's permissions for the user the app runs as. |
| `theme must be a faststudio.theme.Theme, got dict.` | Build a `Theme(...)`. |

The same messages name `logo_dark`, `favicon` and `font_file` for those
options.

**The logo does not show.** Open its URL from the page source (the
`logo_url` in the `fs-config` block): a `404` means the app was not
restarted after the theme changed. If an SVG renders blank or unstyled,
replace `<style>` and `style=` with presentation attributes.

**The color applies in light mode only.** That is intended: set
`primary_dark` for dark mode.

**The font does not apply.** Check that `font_family` is exactly the name
you want in CSS, and that the browser's developer tools show the
`font.<hash>.woff2` request succeeding.
