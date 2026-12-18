# ADR-0025: Internationalization (English, Uzbek, Russian)

- Status: Accepted (2026-12-15, maintainer approval of PR #82, after the
  M50 architect review, docs/plans/v0.6.md §8)
- Date: 2026-12-15
- Builds on: ADR-0003, ADR-0005, ADR-0006, ADR-0007, ADR-0015, ADR-0022,
  ADR-0024. Plan: docs/plans/v0.6.md
- Errata: 2026-12-18 (maintainer approval, after the M56 docs review):
  §5 no longer lists guards among the callers of `request_locale` (an
  `AccountGuard` receives no request), and §7 spells "Oʻzbekcha" with
  U+02BB, as the code does. No decision changes.

## Context

FastStudio speaks English only:
- About 190 strings are hardcoded in the SPA.
- The server writes English into:
  - error `message`s and validation issue `msg`s, through `api/errors.py`
    `_MESSAGES`, `api/write.py`, `schemas/_dynamic.py`,
    `auth/validators.py`, `auth/guard.py`, `api/actions.py` and
    Pydantic's own messages;
  - dashboard labels ("Other", "(none)", "Count", Yes/No);
  - the export header suffix `" (label)"`.
- The shell has a fixed `<html lang="en">`.
- Host labels are single strings: `ModelAdmin.name`, `column_labels`,
  action labels, widget titles and `Admin(title=)`.

The maintainer decided (2026-12-15):
- **Locales:** ship English, Uzbek (Latin script, `uz`) and Russian.
- **Choosing the locale:** locales are configured on the admin. The first
  visit follows the browser's `Accept-Language`, and the user can switch.
- **What is translated:** every FastStudio string, in the SPA and in API
  messages. Hosts can give their own labels per locale.

## Decision

### 1. Configuration

Two new keyword arguments on `Admin`:
- `locales: Sequence[str] = ("en",)`
- `default_locale: str | None = None`. `None` means the first entry of
  `locales`.

Validation rules, checked at construction:
- Every locale must be built in: `en`, `uz` or `ru`. Host catalogs are a
  later, additive change.
- There must be at least one locale, and no duplicates.
- A bare `str` is refused, with a message asking for a tuple.
- `default_locale` must be in `locales`.

A violation raises `ConfigurationError`.

`uz` is Uzbek in Latin script. Until a Cyrillic catalog ships, `uz-Cyrl`
is truncated to `uz` (§2).

### 2. Negotiation

`SecurityHeadersMiddleware`, the outermost middleware, resolves the
request locale once per request. It stores the result on the scope.

**Input.** Only the `Accept-Language` header. FastStudio adds no cookie,
query parameter or header of its own, and stores nothing on the server.

**Parsing.** Only the first 256 bytes are considered, cut at the last
comma. Only the first 16 tags are considered, and the rest is ignored. A
tag longer than 35 characters, or otherwise malformed, is skipped.
Parsing never raises.

**Matching.** An RFC 4647 "lookup" against `locales`, in q-value order:
- Tags are truncated from the right, so `uz-Latn-UZ` → `uz-Latn` → `uz`,
  and `ru-RU` → `ru`.
- Matching ignores case.
- Ties keep header order.
- `*` and `q=0` are ignored.
- With no match, the result is `default_locale`.

**Single locale.** With one configured locale, the header is not parsed
at all.

**Response headers.** These are added only with more than one locale:
- The same middleware appends `Accept-Language` to `Vary`. It never
  replaces an existing `Vary`.
- It sets `Content-Language` on the shell, API JSON responses and error
  responses, including 500s and the trailing-slash redirect.
- Neither header is added on `/assets/`, `/branding/` (ADR-0026), file
  downloads or exports, because none of them depends on the locale (§6).
  The export route sets a locale-independent mark, like the download
  mark, and the middleware skips both headers on marked responses.

**How the SPA sends the locale.** The SPA sends
`Accept-Language: <chosen locale>` on every API call. Both request paths
in `frontend/src/api/client.ts` set it: `request()` and the XHR upload
`sendUpload()`.
- `Accept-Language` is not a forbidden header for fetch or XHR, and the
  requests stay same-origin, so CSRF and the same-origin guard are
  unchanged.
- Navigations (export links, file links, the first page load) carry the
  browser's own header.

### 3. The shell

`render_index` takes the negotiated locale:
- **`lang`.** It rewrites `<html lang="…">` with one anchored regex.
  `validate_template` fails if the template has no such element.
- **Config.** `SpaConfig` gains `locale: str = "en"` and
  `locales: list[str] = ["en"]`. With a single locale the shell is the
  v0.5 shell plus these keys at their defaults. The frontend parser
  ignores unknown keys, so older SPAs are unaffected.
- **Title.** `SpaConfig` also gains `titles: dict[str, str] = {}`. It is
  filled only when `Admin(title=)` is a mapping, with one entry per
  configured locale, already resolved through the fallback order (§5), so
  the SPA needs no fallback logic of its own. The login page can then show the title in the chosen
  locale, because `/meta` needs a session.

**Render cache.** The key becomes `(admin_root, locale)`. Only configured
locales can be keys, never raw header text. The cap becomes 16 roots
times the number of configured locales, at most 48 entries.

**Start-up order in the SPA:**
1. A stored choice (`localStorage["faststudio:locale"]`), if it is still
   in `locales`.
2. Otherwise `SpaConfig.locale`.

The SPA then sets `document.documentElement.lang` and `document.title`
from the result.

### 4. Server messages

**Catalogs.** `faststudio/_i18n/en.py`, `uz.py` and `ru.py` map stable
message ids to either of these:
- a `str` with `{name}` placeholders, filled through a mapping that
  allows only the documented names;
- a plural entry with the CLDR categories of its locale:
  - `ru`: `one`, `few`, `many`, `other`;
  - `en` and `uz`: `one`, `other`.

  The category is chosen by hand-written rules in `_i18n/plural.py`, with
  no dependency.

**Host nouns.** A message never joins a count to a host noun, because a
host `name_plural` cannot supply Russian count forms. `delete_selected`'s
result text becomes "Deleted: {count}", and the UI already shows the
model.

**Built-in text behind public `str` APIs.** Some public signatures are
frozen as `str`:
- `PasswordValidator.validate() -> str | None` and
  `validate_password() -> list[str]`;
- `WriteRefused(code, message: str)`, raised with English text by
  `FlagAccountGuard`.

These signatures do not change. Instead, built-in validators and guards
return or raise a private `str` subclass, `_i18n.Text(id, **params)`,
whose string value is the English text. The API layer translates `Text`
instances for the request locale. Any other `str`, which is host text,
passes unchanged. The CLI keeps printing English.

**Translated:**
- `_MESSAGES`;
- FastStudio's own validation issue texts: write, upload, action keys,
  dynamic-schema validators, password validators and the account guard;
- the `delete_selected` label, confirmation and result;
- the dashboard's "Other", "(none)", "Count", "Yes" and "No";
- the `name`, `name_plural` and `column_labels` of `contrib.auth` (User,
  Group, Permission) and of `contrib.audit` ("Audit event", "Audit log").
  These pass through the public mapping form (§5).

**Pydantic issues.** Translated from `type` and `ctx` with a fixed table:
`missing`, `extra_forbidden`, `string_too_short`, `string_too_long`,
`string_type`, `int_parsing`, `float_parsing`, `decimal_parsing`,
`bool_parsing`, `date_parsing`, `datetime_parsing`, `greater_than_equal`,
`less_than_equal`, `enum` and `literal_error`. Any other type keeps
Pydantic's English `msg`.

In `en`, every Pydantic `msg` passes through unchanged. The table is used
only for `uz` and `ru`, so the English output never changes (the v0.5.0
compat test pins one such message). `ctx` is read internally before it is
dropped (`errors(include_context=False)` today) and is still never sent.

**Unchanged:** `code`, `type` and `loc` stay as they are; only
`message`/`msg` change.

**Stays English or as given:**
- logs, the audit log, CLI output and `ConfigurationError` messages;
- host messages given as plain strings;
- `extra_permissions` descriptions and permission rows stored in the
  database.

### 5. Host labels per locale

The new public module `faststudio.i18n` exports:
- `LocalizedText = str | Mapping[str, str]`;
- `request_locale(request: Request) -> str`. It returns the request's
  locale, which is always a configured one. Host code that receives
  `request` (actions, `visible_rows`, `has_*_permission`) can use it to
  pick its own text, for example for `ActionRefused` or an action's return
  message. Outside an admin request (no negotiated locale in the scope),
  `request_locale` raises `FastStudioError`. Guards receive no request
  (`AccountGuard.before_write(session, user, intent)`), so a host guard's
  `WriteRefused` carries one text.

These options accept `LocalizedText`:
- `ModelAdmin.name`, `ModelAdmin.name_plural`, and the values of
  `ModelAdmin.column_labels`;
- `action(label=…, confirm=…)`;
- the `title` of `Metric`, `RecentRecords` and `Chart`;
- `Admin(title=…)`.

`ActionRefused`, action return messages and `WriteRefused` stay `str`.
The first two are created where `request_locale` is available; a host
`WriteRefused` is one text (built-in guards raise `Text`, which the API
layer translates).

**Mapping rules:**
- Keys must be built-in locales (`en`, `uz`, `ru`); an unknown key is a
  `ConfigurationError`. This catches typos.
- Keys for locales the admin does not configure are ignored. This lets
  `contrib` and ModelAdmins shared between admins pass all three.
- The mapping must have a non-empty text for `default_locale` or for
  `en`.
- Each value passes the checks a plain string passes today: length, and
  no control or invisible formatting characters.
- **`name_plural`.** If `name` is a mapping with any key other than `en`,
  `name_plural` is required. Without it, `register()` raises
  `ConfigurationError`, because the English plural rule cannot inflect
  other languages.

**Resolution.** Text is resolved in this order: the request locale, then
`default_locale`, then `en`. Keys for unconfigured locales are never
chosen for a request locale, but `en` stays the last fallback even when
it is not configured. A plain string is used as is in every
locale.

**When the checks run:**
- Shape (types, keys, values) is checked as early as possible: at
  declaration in `@action(...)` and in the widget constructors, and at
  `register()` for `ModelAdmin` options.
- The `default_locale` or `en` rule is checked as soon as the admin's
  locales are known:
  - in `Admin.__init__` for `title` and for widgets, because the
    dashboard is already validated there (`admin.py`);
  - in `register()` for `ModelAdmin` options and actions.

**Readable attributes:**
- `Admin.title` keeps returning `str`, the `default_locale` text.
- A widget's `title` keeps the value as given; a mapping is stored as a
  read-only `MappingProxyType`.
- Code that reads `ModelAdmin` options must expect the wider type. The
  upgrade guide says so.

**Rendering.** `/meta` and widget data are already built per request
(`schemas/_meta.py`), so they render in the request locale.

**Not translated.** Labels generated from identifiers (`humanize`,
`_pluralize`). The docs show how to translate them with `column_labels`,
`name` and `name_plural`.

### 6. Exports

An export is a plain navigation (`<a href download>`), so it cannot carry
the SPA's chosen locale. Exports therefore always use `default_locale`:
- for header labels;
- for the `" (label)"` suffix (ADR-0022).

This keeps them stable for scripts, whatever the request's language.
Export error bodies (for example `422 export_too_large`, opened by a
navigation) also use `default_locale`.
Exports carry no `Vary: Accept-Language`.

### 7. SPA catalogs and formatting

- **Catalogs.** `frontend/src/i18n/en.ts` is the source catalog, a nested
  object of strings. `uz.ts` and `ru.ts` are typed `satisfies Catalog`, so
  a missing key fails `tsc`.
- **Helpers.**
  - `t(key, params)` fills `{name}` placeholders.
  - `plural(key, count)` uses `Intl.PluralRules(locale)`.
- **Formatting.** Every `Intl.*` and `toLocaleString` call passes the
  active locale. This removes the hardcoded `en-US` in `ExportMenu.tsx`.
- **Switching.** A switch:
  - updates `document.documentElement.lang` and `document.title`;
  - stores the choice;
  - invalidates every query, so `/meta`, lists and widgets are fetched
    again.
- **Switcher.** It appears in the account menu and on the login page,
  only when `locales` has more than one entry. Each language is named in
  its own language: "English", "Oʻzbekcha", "Русский".
- **Dependencies.** None: no i18next, FormatJS or Babel.

### 8. Guards

- **Catalog parity.** Python and TypeScript tests check that every catalog
  has exactly the keys of `en`, with the same placeholder names in each
  message. Plural entries must have exactly their locale's categories.
- **Literal text scan.** A vitest scan of `frontend/src` (tests excluded)
  fails on these English literals:
  - JSX text children;
  - letter-bearing `aria-label`, `title`, `placeholder` and `alt`
    attributes that are not a `t(...)`/`plural(...)` call or a server
    value;
  - string literals passed to `new ApiError(...)`, to `toast*(...)` and
    to `document.title =`;
  - in `.ts` modules under `api/` and `lib/`, string literals that
    contain a letter and a space, outside imports, object keys and type
    positions.

  The scan needs no dependency. An explicit allowlist covers proper nouns
  such as "FastStudio".
- **No silent loss of `Text`.** Any `str` operation on a `Text` (strip,
  slicing, `plain_message`, f-strings) returns a plain `str`, which would
  stay English. So `Text` is translated before any sanitizing, and for
  each built-in `Text` producer (each password validator and each
  `FlagAccountGuard` refusal) an integration test asserts the `ru` output
  end to end.
- **Negotiation property tests.** Arbitrary headers never raise, and the
  result is always a configured locale.

## Consequences

- Admins can use FastStudio in Uzbek or Russian, and hosts translate
  their own labels where they declare them.
- The error contract is unchanged; only human text varies by locale.
- A new small public module, `faststudio.i18n`, gives one place to grow
  the label type later, for example to lazy text or host catalogs.
- Translations must be kept complete, and the parity tests enforce it.
- With more than one locale, API responses vary by `Accept-Language`.
  Caches in front of the admin must respect `Vary`; every response other
  than `/assets` and `/branding` is already `no-store`.

## Alternatives considered

- **gettext/Babel catalogs (`.po`/`.mo`).** Rejected: a runtime dependency
  and a compile step, for three locales and about 300 strings.
- **Server stays English; the SPA translates error codes.** Rejected: API
  clients and the SPA would disagree, and the maintainer chose to
  translate server messages too.
- **A locale cookie or a per-user locale column.** Rejected: FastStudio
  creates no tables, and a cookie adds state. `Accept-Language` from the
  SPA is enough.
- **Widening `ActionRefused` and other request-time messages to
  mappings.** Rejected: they cannot be checked at startup, and the
  action's success message would also need widening.
  `request_locale(request)` covers all of them with one function.
- **Keys must be among the admin's `locales`.** Rejected: `contrib`, which
  may use only the public API, cannot know an admin's locales, so every
  single-locale app using `contrib.auth` would fail.
- **Host-provided catalogs in v0.6.** Deferred: the mapping form covers
  host labels, and catalogs can be added later without breaking
  anything.
