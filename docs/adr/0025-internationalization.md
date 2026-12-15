# ADR-0025: Internationalization (English, Uzbek, Russian)

- Status: Proposed (2026-12-15, M50)
- Date: 2026-12-15
- Builds on: ADR-0003, ADR-0005, ADR-0006, ADR-0007, ADR-0015, ADR-0024.
  Plan: docs/plans/v0.6.md

## Context

FastStudio speaks English only:
- About 190 strings are hardcoded in the SPA.
- The server writes English into error `message`s and validation issue
  `msg`s: `api/errors.py` `_MESSAGES`, `api/write.py`,
  `schemas/_dynamic.py`, `auth/validators.py`, `api/actions.py` and
  Pydantic's own messages.
- The dashboard has English labels ("Other", "(none)", "Count", Yes/No).
- The shell has a fixed `<html lang="en">`.

Host labels (`ModelAdmin.name`, `column_labels`, action labels, widget
titles, `Admin(title=)`) are single strings.

The maintainer decided (2026-12-15):
- **Scope:** Ship English, Uzbek (Latin script, `uz`) and Russian.
- **Choosing the locale:** Locales are configured on the admin. The first
  visit follows the browser's `Accept-Language`, and the user can switch.
- **What is translated:** Every FastStudio string, in the SPA and in API
  messages. Hosts can give their own labels per locale.

## Decision

### 1. Configuration

The `Admin` constructor gets two new keyword arguments:
- `locales: Sequence[str] = ("en",)`
- `default_locale: str = "en"`

The rules:
- Every locale must be built in: `en`, `uz` or `ru`. Hosts cannot add
  catalogs in v0.6; that is a later, additive change.
- There are no duplicates and at least one locale.
- `default_locale` must be in `locales`.
- A violation is a `ConfigurationError` at construction.

With the default single locale, FastStudio behaves exactly as in v0.5:
- There is no negotiation.
- The `Vary` and `Content-Language` headers are not added.
- There is no switcher.
- The wire output is unchanged, as `tests/compat/test_v0_5_0.py` checks.

### 2. Negotiation

`faststudio/_i18n/negotiate.py` resolves the request locale once per
request and stores it on the scope.

- **Input:** The `Accept-Language` header only. FastStudio adds no cookie,
  query parameter or header of its own, and the server stores nothing.
- **Matching:** An RFC 4647 "lookup" against `locales`, in q-value order.
  Tags are truncated from the right, so `uz-Latn-UZ` tries `uz-Latn`
  and then `uz`, and `ru-RU` tries `ru`. Matching ignores case. Ties keep
  header order. `*` and `q=0` are ignored. If nothing matches, the result
  is `default_locale`.
- **Limits:** At most 256 bytes and 16 tags are parsed, and a tag is at
  most 35 characters. Anything malformed or over the limits falls back to
  `default_locale`. It is never an error.
- **Headers:** With more than one locale, every admin response carries
  `Vary: Accept-Language` and `Content-Language: <locale>`, including the
  shell, the API and errors.

The SPA sends `Accept-Language: <chosen locale>` on every API call. The
header is set in one place (`frontend/src/api/client.ts`), so the API
follows the user's choice even when the browser's own languages differ.
`Accept-Language` is a CORS-safelisted header, so CSRF and the same-origin
rules are unchanged.

### 3. The shell

`render_index` takes the negotiated locale:
- It rewrites `<html lang="…">` in the template.
- The `SpaConfig` JSON gains `locale: str` and `locales: list[str]`. This
  is additive: the defaults are `"en"` and `["en"]`, and older SPAs ignore
  unknown keys.

The render cache key becomes `(admin_root, locale)`. Only configured
locales can be keys, never raw header text, so the cache stays bounded at
16 roots times 3 locales.

The SPA starts with this order:
1. a stored choice (`localStorage["faststudio:locale"]`), if it is still
   in `locales`;
2. otherwise `SpaConfig.locale`.

### 4. Server messages

**Catalogs.** `faststudio/_i18n/en.py`, `uz.py` and `ru.py` are typed
`dict[str, str]` maps from stable message ids to text. `{name}`
placeholders are filled with `str.format_map` on a mapping that allows
only the documented names.

**What is translated:**
- the `_MESSAGES` table;
- FastStudio's own validation issue messages (write, upload, action
  keys, dynamic-schema validators, password validators);
- the built-in `delete_selected` label, confirmation and result text;
- the dashboard labels "Other", "(none)", "Count", "Yes" and "No";
- the `contrib.auth` model names (User, Group, Permission, and their
  plurals), which contrib passes through the public mapping form (§5).

**Pydantic issues.** These are translated from `type` and `ctx` with a
fixed table: `missing`, `extra_forbidden`, `string_too_short`,
`string_too_long`, `string_type`, `int_parsing`, `float_parsing`,
`decimal_parsing`, `bool_parsing`, `date_parsing`, `datetime_parsing`,
`greater_than_equal`, `less_than_equal`, `enum` and `literal_error`. Any
other type keeps Pydantic's English `msg`.

**Unchanged.** `code`, `type` and `loc` stay the same, and only
`message`/`msg` change. API clients that branch on codes are unaffected.

**Stays English:**
- logs and the audit log, which store codes and English;
- CLI output;
- `ConfigurationError` messages;
- any message a host gives as a plain string.

### 5. Host labels per locale

These options widen from `str` to `str | Mapping[str, str]`:
- `ModelAdmin.name` and `ModelAdmin.name_plural`;
- the values of `ModelAdmin.column_labels`;
- `action(label=…, confirm=…)`;
- `ActionRefused(message)`;
- the `title` of `Metric`, `RecentRecords` and `Chart`;
- `Admin(title=…)`.

The mapping rules:
- A mapping must have a non-empty text for `default_locale`.
- Its keys must be among the admin's `locales`.
- Each value passes the same checks a plain string passes today (length,
  no control or invisible formatting characters).

The checks run at the earliest point where `locales` is known:
- `Admin.__init__` for `title`;
- `register()` for `ModelAdmin` options, actions and widgets of that
  model (the ADR-0024 §2 pattern).

When a model or widget declares a mapping before it is registered, only
its shape is checked at declaration.

A missing locale falls back to `default_locale`. `/meta` and widget data
are already built per request (`schemas/_meta.py`), so they render in the
request locale. A plain string is used as is in every locale.

No new public name is added: the type is written inline in the signatures
and docs. Labels generated from identifiers (`humanize`, `_pluralize`) are
not translated. The docs show how to translate them with `column_labels`,
`name` and `name_plural`.

### 6. SPA catalogs and formatting

**Catalogs.** `frontend/src/i18n/en.ts` is the source catalog, a nested
object of strings. `uz.ts` and `ru.ts` are typed `satisfies Catalog`, so a
missing key fails `tsc`.

**Helpers.** `t(key, params)` replaces `{name}` placeholders.
`plural(key, count)` picks a form with `Intl.PluralRules(locale)`:
- Russian uses `one`, `few`, `many` and `other`;
- English and Uzbek use `one` and `other`.

**Formatting.** Every `Intl.*` and `toLocaleString` call passes the active
locale. This removes the hardcoded `en-US` in `ExportMenu.tsx`.

**Switching locale.** It updates `document.documentElement.lang` and
stores the choice. It also invalidates every query, so `/meta`, lists and
widgets are fetched again in the new locale.

**Switcher.** It is a menu in the account menu and on the login page, and
it is rendered only when `locales` has more than one entry. Each language
is named in its own language: "English", "O'zbekcha" and "Русский".

**No dependency.** There is no i18next, FormatJS or Babel; `Intl` is
enough.

### 7. Guards

- Python and TypeScript tests check that every catalog has exactly the
  keys of `en`, with the same placeholder names in each message. The
  Russian plural entries must have all four forms.
- A vitest scan of `frontend/src/**/*.tsx` (tests excluded) fails on JSX
  text children and on the attributes `aria-label`, `title`, `placeholder`
  and `alt` that contain letters and are not a `t(...)`/`plural(...)` call
  or a value from the server. It needs no dependency. An explicit
  allowlist covers proper nouns such as "FastStudio".
- Negotiation gets property tests: arbitrary headers never raise, and the
  result is always a configured locale.

## Consequences

- Admins can use FastStudio in Uzbek or Russian. Hosts translate their own
  labels where they declare them.
- The error contract is unchanged; only human text varies by locale.
- Translations must be kept complete; the catalog parity tests enforce it.
- With more than one locale, responses vary by `Accept-Language`. Caches
  in front of the admin must respect `Vary` (every non-asset response is
  already `no-store`).

## Alternatives considered

- **gettext/Babel catalogs (`.po`/`.mo`).** Rejected: they add a runtime
  dependency and a compile step, for three locales and about 300 strings.
- **Translating error codes only in the SPA, with the server staying
  English.** Rejected: API clients and the SPA would disagree, and the
  maintainer chose server messages too.
- **A locale cookie or a per-user locale column.** Rejected: there are no
  tables (hard constraint 3), and a cookie adds state.
  `Accept-Language` from the SPA is enough.
- **Host-provided catalogs in v0.6.** Deferred: the mapping form covers
  host labels. Custom locales can be added later without breaking anything.
