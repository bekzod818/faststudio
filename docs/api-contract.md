# API contract (v1)

Base path: `{base_url}/api/v1` (default `/admin/api/v1`). Metadata
`schema_version`: `"1"`. The contract is defined by Pydantic models in
`faststudio/schemas/contract.py` (frozen, `extra="forbid"`), exported to
`src/faststudio/schemas/contract.schema.json` and generated into
`frontend/src/api/contract.gen.ts` (ADR-0007). Both artifacts are committed;
CI and pre-commit fail if they drift.

```bash
uv run python scripts/export_contract.py      # Pydantic -> JSON Schema
pnpm -C frontend gen:contract                 # JSON Schema -> TypeScript
uv run python scripts/export_contract.py --check && pnpm -C frontend check:contract
```

`FieldType` and `ErrorCode` are named definitions in the schema (and TypeScript
unions); the frontend must handle every `FieldType` (an exhaustive `switch`
is enforced by `tsc`). `LoginRequest` limits `username` to 150 characters
without control or bidi-override characters, and `password` to 1024
characters; the password never appears in `repr` or validation errors.

**Integers:** JavaScript represents integers exactly only up to ±(2^53 − 1).
Field bounds (`min_value`/`max_value`) and integer defaults outside that range
are published as `null` (the server still enforces bounds), and integer
*values* outside it are sent as strings in `Row.data`.

## Serving and routing

| Path under `base_url` | Behaviour |
|---|---|
| (exactly `base_url`) | 307 redirect to `base_url/` (query string kept) |
| `/api/...` | JSON API; unknown paths are JSON `404`, never the SPA. Cross-origin browser requests (any method) get `403 csrf_failed` (ADR-0008). |
| `/assets/...` | hashed SPA assets (`Cache-Control: public, max-age=31536000, immutable`); missing files are JSON `404` |
| `/branding/{name}` | the theme's files (ADR-0026; see [theming.md](theming.md#where-the-files-are-served)): only content-hashed names built at startup, no session needed, immutable caching, the download CSP, no cookies; every other `/branding/...` path is a `404`, also without a theme |
| `/<file>` | a top-level file of the built SPA (e.g. `favicon.svg`), matched exactly against an allowlist built at startup; never `index.html`, dotfiles or symlinks |
| anything else (GET/HEAD) | the SPA shell (history fallback); other methods get `405` |

**Locale headers (ADR-0025).** With one locale (the default) neither
header below is sent. With more than one, admin responses carry
`Vary: Accept-Language` (added to any existing `Vary`) and
`Content-Language: <the locale used>`, except:
- responses under `/assets/` and `/branding/`;
- upload downloads that succeed (a download's error response, such as a
  bad `inline`, carries both headers);
- exports, which are always in `default_locale`, their error responses
  included (ADR-0025 §6).

The SPA shell is `index.html` with `<base href="{root}/">` and a JSON config
block, where `{root}` is the browser-visible mount root (any proxy
`root_path` + `base_url`). It is rendered per mount root and cached
(ADR-0005, ADR-0008):

```html
<script type="application/json" id="fs-config">{"api_url": "/admin/api/v1", "base_url": "/admin", "locale": "en", "locales": ["en"], "logo_dark_url": null, "logo_url": null, "max_list_offset": 10000, "schema_version": "1", "title": "FastStudio", "titles": {}}</script>
```

With `title={"en": "Shop", "uz": "Doʻkon", "ru": "Магазин"}` and the
locales and theme of `examples/basic` (`("en", "uz", "ru")`, both logos),
a browser asking for Uzbek gets:

```html
<script type="application/json" id="fs-config">{"api_url": "/admin/api/v1", "base_url": "/admin", "locale": "uz", "locales": ["en", "uz", "ru"], "logo_dark_url": "/admin/branding/logo-dark.1da9ed71e9b0478a.svg", "logo_url": "/admin/branding/logo.6c7c89671ece0f5e.svg", "max_list_offset": 10000, "schema_version": "1", "title": "Do\u02bbkon", "titles": {"en": "Shop", "ru": "\u041c\u0430\u0433\u0430\u0437\u0438\u043d", "uz": "Do\u02bbkon"}}</script>
```

`locale` is the negotiated locale and `title` its text; `titles` holds the
resolved title for every configured locale, so the SPA can show it after the
user switches language (empty when `title` is a plain string). `logo_url`
and `logo_dark_url` are absolute app paths or `null`; `logo_dark_url` is
`null` when there is no dark logo or it is the same file (ADR-0026 §5).
`login_notice` (from 1.1, ADR-0031 §1) maps every configured locale to the
`Admin(login_notice=...)` text, resolved like `titles` (the locale, then
`default_locale`, then `en`); it is plain text for the sign-in page, shown
as a text node with `white-space: pre-line`. Without a notice the key is
absent, so the block of an admin without one is unchanged.

The block is the contract model `SpaConfig`; `<`, `>`, `&` and all non-ASCII
characters are `\u`-escaped so no value can close the element. It is public
(served before login), so it carries no version number. It is not part of
the stability promise (ADR-0029 §1.2): the server and the SPA that reads it
ship in the same wheel, so its keys may change in any release. If the SPA is not
built, a `503` placeholder page is served.

## Authentication and CSRF

- The SPA shell (and any admin response) sets `faststudio_csrftoken` when the
  browser has no valid token; the SPA sends it back in `X-FastStudio-CSRF`.
- `POST /auth/login` accepts an anonymous token; on success it sets
  `faststudio_session` and a new token bound to the session.
- Every other unsafe request needs the session-bound token. Missing or wrong
  tokens get `403 csrf_failed` before routing (also for unknown paths). If
  the request carries a session cookie that is no longer valid (expired,
  idle, tampered), it gets `401 not_authenticated` instead, also before
  routing, with that cookie cleared and an anonymous token set.
- A `401 not_authenticated` answer to an unsafe request means nothing was
  executed, so a client may sign in again and resend the same request (the
  admin UI does this once).
- `POST /auth/logout` clears the session and issues a new anonymous token.
- Any `401 not_authenticated` caused by an invalid session also clears it.

### Record keys

Record URLs carry the primary key URL-encoded as one path segment. Keys that
are exactly `.` or `..` are dot segments by the URL standard and cannot be
addressed; avoid them as natural keys.

A key is parsed by its column's type; a key that cannot be parsed is `404`,
like a missing one. A decimal key (or decimal part of a composite key) that
its `Numeric(p, s)` column cannot hold exactly is `404` too, before any
query: more fraction digits than `s` (`12.501`), more integer digits than
`p - s`, or an exponent no database takes (`1E+999999`, `0E+999999`; an
unconstrained `Numeric` takes up to 1000 digits on each side of the point,
and on MySQL and MariaDB, which create it as `DECIMAL(10,0)`, no fraction
and at most 10 integer digits; see Values).
SQLite does not enforce a `Numeric` column's precision, so a row it stored
with more digits than the column declares (or than 1000 on an unconstrained
`Numeric`) cannot be addressed by URL. An equal key in another form still finds the row (`12.5`
for `12.50`). In `actions/{name}` a decimal key that does not fit is `404`,
like a missing record (#173).

A composite primary key (ADR-0020) is one opaque string, `Row.pk`, in the
order of `ModelMeta.pk_fields`. Each part has its usual wire form, then `%`,
`,` and `/` in it become `%25`, `%2C` and `%2F`, and the parts are joined with
`,`: the key `(7, "admin/ops")` is `7,admin%2Fops`. Only that canonical form
is accepted (no other escapes, no lowercase, integers without leading zeros);
anything else is `404`. For compatibility, a decimal part also accepts the
exponent text 1.0.0 sent for it (`1,1E+4` next to `1,10000`); responses always
use the plain form. Single-column keys are never escaped. Clients treat
`pk` as opaque and still URL-encode it as one path segment. Key columns are
create-only: an update that sends one is refused, including columns the mapper
declares as keys (`__mapper_args__["primary_key"]`) without the table flagging them.

## Endpoints

| Method | Path | Session | CSRF | Success |
|---|---|---|---|---|
| POST | `/auth/login` | – | yes (anonymous token) | 200 `{user}` + cookies |
| POST | `/auth/logout` | yes, unless a `session_store` is set (then a logout without a session cookie is also 204) | yes | 204 |
| POST | `/auth/password` | yes | yes | 204 + new session and CSRF cookies, or 204 with the session ended (see [Passwords](#passwords)) |
| POST | `/auth/sign-out-everywhere` | yes | yes | 204 (see [Sessions](#sessions)) |
| GET | `/auth/me` | yes | – | 200 `{user}` |
| GET | `/meta` | yes | – | 200 `MetaResponse` |
| GET | `/models/{identity}/items` | yes | – | 200 `ListResponse` |
| GET | `/models/{identity}/items/{pk}` | yes | – | 200 `Row` |
| POST | `/models/{identity}/items` | yes | yes | 201 `Row` |
| PATCH | `/models/{identity}/items/{pk}` | yes | yes | 200 `Row` |
| DELETE | `/models/{identity}/items/{pk}` | yes | yes | 204 |
| GET | `/models/{identity}/fields/{field}/choices` | yes | – | 200 `ChoicesResponse` |
| GET | `/models/{identity}/items/{pk}/links` | yes | – | 200 `LinkCountsResponse` |
| GET | `/models/{identity}/export?format=csv` | yes | – | 200 file (see [Export](#export)) |
| POST | `/models/{identity}/fields/{field}/upload` | yes | yes | 201 `UploadResponse` (see [Uploads](#uploads)) |
| GET | `/models/{identity}/items/{pk}/files/{field}` | yes | – | 200 file (see [Uploads](#uploads)) |
| GET | `/dashboard/{id}` | yes | – | 200 `WidgetData` (see [Dashboard](#dashboard)) |
| POST | `/models/{identity}/items/{pk}/password` | yes | yes | 204 |
| POST | `/models/{identity}/actions/{name}` | yes | yes | 200 `ActionResponse` (see [Authorization](#authorization-adr-0011)) |

### List query parameters

| Param | Rules |
|---|---|
| `page` | integer ≥ 1 (default 1), up to the last reachable page: `ceil(max_list_offset / page_size)` (offset cap, below) |
| `page_size` | 1 … `max_page_size` (default `ModelAdmin.page_size`) |
| `q` | ≤ 200 characters, no control characters, trimmed; case-insensitive *contains* across `search_fields` with bound parameters; `%`, `_` and `\` match literally; ignored if none declared |
| `ordering` | `field` or `-field`, comma-separated, at most 5, no repeats; each must be in `sortable_fields`; an empty value is `400` (omit the parameter for the default). The primary key is appended as a tie-breaker. Default: `ModelAdmin.ordering`, else primary key |
| `filter[field]` | `field ∈ list_filter`, of kind `boolean`, `choice` or `relation`; value `true`/`false` (boolean), a declared choice value (choice), a key of the target (relation: parsed with the foreign-key column's own type and, for an integer column, its range, as writes parse it; a decimal key in plain notation of at most 40 characters; a value out of range is `400`), or `null` if the column is nullable |
| `filter[field][gte]`, `filter[field][lte]` | `field ∈ list_filter`, of kind `date_range`, `datetime_range` or `number_range` (ADR-0032); either bound or both, inclusive; `gte` after `lte` is `400`. `date_range`: `YYYY-MM-DD`. `datetime_range`: ISO 8601 `YYYY-MM-DDThh:mm[:ss[.ffffff]]` with an optional `Z` or `±hh:mm` offset, at most 40 characters, never a date alone; on a `DateTime(timezone=True)` column an offset is converted to UTC and no offset means UTC, on a naive column an offset is `400` (the write rules; see configuration.md, "Time zones in datetime filters"). `number_range`: plain notation `-?digits[.digits]`, at most 40 characters, no exponent; integer columns refuse fractions and values outside the column's range, `Numeric` compares exact decimals, `Float` finite floats |
| `related_to`, `parent` | a related panel (ADR-0021), always together: `related_to=<parent identity>.<relationship>` names an entry of the parent's `ModelMeta.related` whose `target_identity` is this model, and `parent` is the parent's key. Lists only that parent's children, on top of every other rule of this list. The parent is checked like `GET /models/{parent}/items/{pk}`: no view permission on the parent model is `403`; a missing parent, one outside the parent's visibility and one the view hook refuses are all `404 not_found`. A malformed pair, an unknown parent model, or a relationship the parent does not declare as a panel of this model is `400`; the parent's view permission is checked before its panels, so an admin without it gets `403` for any relationship name |

Any other parameter, a repeated parameter or a value outside these rules
returns `400 invalid_query`; messages name the parameter, never the value.
Filter keys match `filter\[([^\[\]]+)\](?:\[(gte|lte)\])?` exactly; a range
kind without a bound (`filter[created_at]=...`), a bound on another kind
(`filter[is_active][gte]=...`) and a bound given twice are `400` too. A
relation filter checks nothing on the target: it compares a key column of
rows the admin may already see. In a URL, encode an offset's `+` as `%2B`.

**Offset cap.** A list never skips `max_list_offset` rows or more (an
`Admin` argument, default 10 000, at most 10 000 000; see
[configuration.md, "Deep pagination"](configuration.md#deep-pagination)).
A page is reachable while `(page - 1) * page_size < max_list_offset`, so
the last reachable page is `ceil(max_list_offset / page_size)`; a later
page is `400 invalid_query`. The choices endpoint follows the same rule
with its page size of 20. The SPA reads the cap from `SpaConfig.max_list_offset`.

Each `ModelMeta.related` entry (`name`, `label`, `target_identity`,
`fk_field`) is a panel of child records. Panels whose child model is not
registered, or that the admin may not view, are left out. Children are
created, edited and deleted through the child model's own routes, with
`fk_field` set to the parent's key.

### Rows

- `data` holds the `list_display` fields in lists and every visible field when
  retrieving one record.
- `labels` maps each foreign-key field to the display label of the referenced
  record when its model is registered. The label is the target's first
  visible string/text field (`list_display` first), falling back to its
  primary key (also used when the value is empty); `__str__` is never used.
  Labels are at most 200 characters. With inheritance, only rows of the
  registered target class are labelled. A stored value the target's key
  column cannot hold (written outside the admin, with no database foreign
  key) is not looked up, as no target row can have it (#191).
- **Many-to-many fields** (`ModelAdmin.many_to_many`, ADR-0010) appear only
  when retrieving one record:
  - `data[field]` is the list of linked target keys in key order, in the same
    wire form as foreign keys;
  - `many_labels[field]` maps each key (as a string) to its label, which falls
    back to the key when the target model is not registered or has no row
    for it;
  - at most `max_items` keys are returned. When more links exist, the field
    is listed in `truncated` and is read-only for that record.

  `many_labels` and `truncated` are always present, and empty in lists and
  for models without many-to-many fields.
- **`account_protected`** (from 1.1, ADR-0031 §2) is `true` on list and item
  rows of a protected account (rows of the model the auth backend's account
  guard covers), and `false` everywhere else, including dashboard rows and
  the minimal row of a create without view permission. Writes to a protected
  account answer `409 protected_account` (see "Account safety" below); the
  SPA hides edit, delete, set-password and selection for such rows.
- Integers outside ±(2^53 − 1) are strings, also when nested inside JSON values.
- Unsupported values are shown as text (binary data as `<N bytes>`, other
  values truncated to 200 characters).

### Authorization (ADR-0011)

Every model route resolves the admin's permissions once per request and asks
the `ModelAdmin` permission hooks. Without a permission backend every admin
holds every permission and only `can_create` / `can_edit` / `can_delete`
apply (v0.1 behaviour). Refusals are `403 forbidden`, checked before the
body is read:

| Route | Needs |
|---|---|
| `GET /meta` | lists only models the admin may view; `permissions` gives `view`, `create`, `edit`, `delete` per model |
| `GET items` | view |
| `GET items/{pk}` | view; a record the object-level hook refuses answers **`404`**, like a missing one |
| `GET items/{pk}/links` | delete (also on the record); a record hidden from retrieve is `404` |
| `GET fields/{field}/choices` | create or edit on the model, or view on the model for a `relation` filter in `list_filter` (ADR-0032 §3); and view on the target. A view-only admin asking about any other field (outside `list_filter`, or a `list_filter` field of another kind) gets `403` |
| `GET export` | view (the hook without an object), `ModelAdmin.can_export` and `"<identity>.export"` (ADR-0022) |
| `POST items` | create |
| `PATCH items/{pk}` | edit (also on the record); `edit` implies `view`; a record hidden from retrieve is `404` |
| `DELETE items/{pk}` | delete (also on the record; `404` if it does not exist or is hidden from retrieve) |
| `POST actions/{name}` | run an action (ADR-0015) on `{"pks": [...]}` (1 to `max_action_keys` distinct keys): model view and the action's permission (`403`), every key must be a visible record (`404`, like a missing one), every record must pass the view hook (`404`) and, for `edit`/`delete` actions, the matching object hook (`403`); all or nothing. More keys than `max_action_keys` is `422` at `["pks"]` (`type: "too_long"`); a key that does not parse is `422` at `["pks", index]` and the same record listed twice is `422` at `["pks"]` (both `type: "value_error"`). Answers `ActionResponse {message, count}`; `message` is plain text |

- **Related models the admin may not view** (A1): their labels fall back to
  the key (`labels`, `many_labels`), `/meta` gives the field no target
  (`target_identity: null`) and marks it `readonly`, and sending it is `422`
  with `type: "extra_forbidden"`, like any readonly field.
- **Create without view** returns `201` with a minimal `Row`: `pk` and the
  submitted fields only; `labels`, `many_labels` and `truncated` are empty.
  **Delete without view** works (`204`). Both are API-only: the model is not
  in `/meta`, so the UI cannot reach it.
- **Escalation rules** (writes by an admin who does not hold every
  permission): changing the superuser-like flag (`account.admin_flag`),
  editing or deleting an account that holds every permission, and any write
  that could give anyone a permission the admin does not hold (grants, group
  membership, from either side, or renaming a permission) are `403
  forbidden`, before the account guard. Removals are always allowed. The
  checks lock the rows they read, so two concurrent writes to related
  accounts or groups may deadlock; the loser gets `409 conflict`.
- **Row-level visibility** (`ModelAdmin.visible_rows`, ADR-0014): rows
  outside the admin's scope are left out of lists, `total` and choices; as a
  relation target they are labelled with their key; as a single record they
  are `404 not_found`; as a key sent in a write they are `422` with
  `type: "foreign_key"`, exactly like a missing key. Only keys a write adds
  or changes are checked, and links to hidden targets survive a replace. A
  create or update that would leave the row (or a linked target) outside the
  scope is `403 out_of_scope` and changes nothing. Object-level hooks alone
  (`has_view_permission(request, obj)`) do not filter lists or choices.

### Passwords

Both endpoints exist only when the auth backend provides the `accounts`
capability with `password_endpoints` (otherwise `404`);
`MetaResponse.capabilities.change_password` and
`ModelMeta.account.set_password` say whether they are available. Bodies are
strict (`extra="forbid"`, at most 1024 characters per password) and never
echo a password.

- `POST /auth/password` `{current_password, new_password}` changes the
  signed-in admin's password. Each attempt counts against the login rate
  limiters (`429` with `Retry-After` when exhausted). A wrong current
  password is `422` at `["current_password"]` (`type: "invalid"`); a
  refused new password is `422` at `["new_password"]` with one issue per
  reason (`type: "password"`), including reusing the current password. On
  success (`204`) every other session of the account is signed out. A
  `204` has one of two meanings:
  - **the session was renewed:** the response sets a new session cookie and
    a CSRF cookie bound to it;
  - **the session ended** (from 0.8): the password was changed, but the
    session store failed while issuing the new session. The response
    clears the session cookie and sets an anonymous CSRF cookie, as on
    logout. The next request answers `401`; sign in with the new password.

  Steps after the change is committed are best-effort (ADR-0030 §2): a
  shared rate limiter that cannot reset the attempt counter, or a session
  store that cannot revoke the other sessions, is logged and does not
  change the answer. The other sessions still end at their next request,
  because the change moved the account's `auth_version`.
- `POST /models/{identity}/items/{pk}/password` `{new_password}` sets
  another account's password (`204`; that account is signed out
  everywhere). Only for the model holding the admin accounts (`404`
  otherwise); needs every permission and the model's edit permission (`403`,
  checked before the record is looked up), then the edit hook on the
  record (`403`; a record hidden from retrieve is `404`); never for one's
  own account (`403`; use `/auth/password`).
- Both answer `409 protected_account` for a protected account (ADR-0031 §2):
  `/auth/password` when the signed-in account is protected, before the rate
  limiters and the password check; the set-password route after every
  check above. For a protected signed-in account,
  `MetaResponse.capabilities.change_password` is `false`.

### Sessions

`POST /auth/sign-out-everywhere` (no body) ends every session of the
signed-in admin, this one included. It exists only when the auth backend
provides `session_revocation` (otherwise `404`);
`MetaResponse.capabilities.sign_out_everywhere` says whether it does. It
needs a session (`401`) and the CSRF header. On success (`204`) the session
cookie is cleared and an anonymous CSRF cookie is set, as on logout; every
other session of the account gets `401` on its next request. A protected
signed-in account (ADR-0031 §2) gets `409 protected_account` and keeps its
sessions; `MetaResponse.capabilities.sign_out_everywhere` is `false` for it.

With `session_idle_timeout`, any authenticated API response may carry a
renewed `faststudio_session` cookie (same session, later last-seen time;
`Max-Age` is the remaining absolute lifetime). Responses are always
`Cache-Control: no-store`. A `401` never renews the cookie. A write whose
session cookie has expired is `401 not_authenticated` (not `403
csrf_failed`); the response clears that cookie and sets an anonymous CSRF
cookie, so the client can sign in again and resend the write.

### Export

`GET /models/{identity}/export?format=csv|xlsx` (ADR-0022) returns the records a
list with the same `q`, `ordering` and `filter[...]` parameters would show,
in one file. `format` is required; `page`, `page_size`, `related_to` and
`parent` are refused (`400`). Checks run in this order, each before any
byte of the file:

1. the view permission and the `has_view_permission` hook (without a
   record), export turned on for the model (`can_export`), and the export
   permission (`403`);
2. parameters (`400`); `format=xlsx` without the `faststudio[excel]` extra is
   `422 validation_error` with one issue at `["query", "format"]` (type
   `extra_required`);
3. one export at a time per admin account and process (`429 rate_limited`);
4. the row count: more than `max_export_rows` is `422 export_too_large`;
5. the audit event (action `export`, no key; fails open).

The answer is `text/csv; charset=utf-8`, UTF-8 with a byte-order mark,
`Content-Disposition: attachment; filename="<identity>-<UTC date>.csv"`. The
header row holds the `export_fields` labels; a foreign key column whose
target model is registered is followed by a `<label> (label)` column (the
key when the target model or row is hidden from the admin). Headers and every
error of the route (401 and 404 included) are in the admin's
`default_locale`; no export response varies by `Accept-Language` (ADR-0025 §6). Values have
their API form; booleans are `true` / `false`, JSON is compact JSON, nulls
are empty. Text cells starting with `=`, `+`, `-`, `@`, a tab or a carriage
return get a leading `'` (formula injection), whatever the field type;
numbers, booleans and plain negative decimals are never changed. The CSV
body streams: a failure after the first byte ends the download early, never
with a JSON error.

`format=xlsx` answers
`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` with a
`.xlsx` filename: one sheet with the same header and texts, every cell a
string cell (never a formula, no `'` added), control characters removed and
cells cut to 32,767 characters. The workbook is built before the answer
starts, so a failure is an ordinary `500`.

### Uploads

File and image fields (`ModelAdmin.uploads`, ADR-0023) have the field type
`file` or `image` and a `FieldMeta.upload` object `{max_bytes, accept}`
(`accept` is a list of media types or `null` for any); their `max_length`
is `null`. They are never searchable, filterable or sortable.

- **Read:** a file field's value in `Row.data` is `{"name": "<safe name>"}`
  or `null`. The stored key never leaves the server; a stored value that is
  not a key FastStudio wrote reads as `null`.
- **Write** (create and `PATCH`): omit the field to keep the file, send
  `null` to clear it, or send an upload token (a string) to set or replace
  it. The read form is refused like any other value (`422`).

`POST /models/{identity}/fields/{field}/upload` stores one file and answers
`201` with `UploadResponse`:

```json
{ "token": "<opaque, valid one hour>", "name": "photo.png" }
```

- The body is the raw file (any `Content-Type`; the JSON body rules and the
  1 MiB cap do not apply). The original name, percent-encoded UTF-8, goes in
  `X-FastStudio-Filename` (at most 1024 characters); missing, non-ASCII or
  not UTF-8 after decoding is `422` with one issue at
  `["header", "X-FastStudio-Filename"]` (type `filename`). The answer's
  `name` is the safe ASCII name that will be stored.
- Checks, in order: the create or edit permission on the model, hooks
  without a record (`403`); `field` is an upload field the admin may write
  and the admin has a storage (`404` otherwise); `Content-Length` over
  `max_bytes` (`413 payload_too_large`); the name; one upload at a time per
  admin account and process (`429 rate_limited`); the type of the first
  bytes (`422`, one issue at `["body"]`, type `file_type`, an empty file
  included); the size again while streaming (`413`).
- A storage that cannot be reached is `503 service_unavailable`. From 1.1
  (ADR-0031 §4), a storage whose quota the upload would pass is
  `507 storage_full` (`LocalStorage(quota_bytes=...)`, or a host storage
  raising `StorageFull`); a client that does not know the code handles it
  by its status. Nothing is kept after any failure (a failing storage delete is logged, and
  `pruneuploads` collects what remains).

A token is accepted only by a create or update of the same admin account,
model and field, within one hour. Otherwise the write is `422
validation_error` with an issue at `[field]` of type `upload_invalid`
(tampered, expired or foreign token; which check failed is not said). A
token whose key another row already stores in that column is `422`, type
`upload_in_use`; sending a token for the file the record already holds
changes nothing.

`GET /models/{identity}/items/{pk}/files/{field}[?inline=1]` sends a
record's file:

- the record is checked like `GET /models/{identity}/items/{pk}` (view
  permission `403`; missing, hidden or refused by the view hook `404`); an
  unknown or non-upload field, an empty field, a stored value that is not a
  key and a file missing from storage are `404 not_found`; an unreachable
  storage is `503`;
- `inline` must be absent or `1` (`422`, one issue at `["query",
  "inline"]`, type `inline`); other query parameters are ignored;
- the answer is `Content-Disposition: attachment; filename*=UTF-8''<safe
  name>` with the media type from FastStudio's type table by extension
  (`application/octet-stream` for other extensions). With `inline=1`, an
  `image` field whose bytes are PNG, JPEG, GIF or WebP is sent `inline` with
  the sniffed type; everything else stays an attachment;
- headers: `X-Content-Type-Options: nosniff`, `Cache-Control: private,
  no-store`, and `Content-Security-Policy: sandbox; default-src 'none';
  frame-ancestors 'none'; base-uri 'none'; form-action 'none'` instead of
  the admin's CSP. The body streams: a storage failure after the first
  byte ends the download early.

### Dashboard

`MetaResponse.dashboard` lists the widgets of `Admin(dashboard=...)`
(ADR-0024) that the admin may see: those whose model is registered and
viewable (permission and `has_view_permission` without a record), in their
declared order. Each is a `WidgetMeta`:

```jsonc
{ "id": "2", "kind": "chart", "title": "Orders per day", "identity": "orders",
  "fields": null,                     // records: the columns, in order
  "chart_kind": "line",               // chart: "bar" or "line"
  "bucket": "day",                    // chart: "day", "week", "month", or null for categories
  "aggregate": "count",               // chart: count, sum, avg, min or max
  "group_label": "Created at",        // chart: the group field's label
  "value_label": "Count" }            // chart: the aggregated field's label, or "Count"
```

`id` is opaque to clients; today it is the widget's position in
`Admin(dashboard=...)` (`"0"` to `"23"`; ids of hidden widgets are skipped,
never renumbered). The per-kind keys are
`null` for other kinds.

`GET /dashboard/{id}` answers one widget's data, a `WidgetData` tagged by
`kind`. `id` is the decimal position without leading zeros; any other
spelling, an unknown id and a widget the admin may not see are `404
not_found`. Data is computed within the model's `visible_rows`.

```jsonc
// metric: count is an int; sum/min/max of integers an int (a decimal string
// beyond ±(2^53 − 1)); avg of integers a float; Numeric a decimal string at
// the column's scale; Float a float; min/max of dates their API strings;
// over no rows sum is 0 ("0.00" at the scale) and the others null.
{ "kind": "metric", "value": 42 }

// records: rows in the list's Row shape, with the widget's fields
{ "kind": "records", "rows": [Row] }

// chart: points in order; `other` marks the "Other" point of count and sum
// category charts (key null, label "Other"); "(none)" is the group of null
// values (key null, other false). `truncated` is true when avg, min or max
// category groups beyond `limit` were dropped.
{ "kind": "chart", "truncated": false,
  "points": [{ "key": "2026-12-01", "label": "2026-12-01", "value": 3, "other": false }] }
```

Date charts have exactly `limit` points, oldest first, ending with the
current UTC bucket; keys and labels are `YYYY-MM-DD` (day; week: its Monday)
or `YYYY-MM` (month), and empty buckets are `0` (count, sum) or `null` (avg,
min, max). Category keys are the group's wire value (enum member name,
boolean, foreign key); labels are choice labels, "Yes" / "No", or the
foreign-key label (the key when the target model or row is hidden). The
number forms are those of `metric`. See configuration.md, "Dashboard", for
ranking and dialect notes.

### Choices

`GET /models/{identity}/fields/{field}/choices?page=&q=` works only for
foreign-key and many-to-many fields whose target model is registered
(otherwise `404`) and that the admin may view (otherwise `403`). It
returns 20 options per page ordered by label, each `{value: <target pk as
string>, label}`. `page` follows the list rules, offset cap included. `q` searches the target's `search_fields`, or its label field
when it has none (and is ignored if the label is the primary key). Only rows
of the registered target class are offered (joined and single-table
inheritance respected). The list applies the target's `visible_rows`, not
its object-level view hook, like the target's own list.

Forms use it with create or edit permission on the model; a `relation`
list filter uses it with view permission (see Authorization).

`GET .../choices?value=<target key>` returns the one choice for that key,
for labelling a selected value after a reload (ADR-0032 §3):
`{"items": [{value, label}], "total": 1}`. The key is an item lookup
on the target, so it is parsed with the target's primary-key type, like
`items/{pk}`; the row must be within the target's `visible_rows` and pass
its object-level view hook (`has_view_permission(request, obj)`). A key
that does not parse, a decimal key with more digits than the target
column's precision or scale, a missing row, a row out of scope and a row
the hook refuses are all `404 not_found`. `value` stands alone: with `page` or `q`
it is `400 invalid_query`.

### Link counts

`GET /models/{identity}/items/{pk}/links` says how many many-to-many links
deleting the record would remove, for the delete confirmation. It needs the
delete permission (`403` otherwise; `404` for an unknown record) and changes
nothing. `items` lists every affected opted-in field, also those with no
links, except fields of models the admin may not view (the delete still
removes their links: deleting needs only the delete permission on this
model). The order is: the model's own fields, then fields of other registered
models whose target is this model. Each entry is `{identity, field, label,
count}`, where `identity` is the model that declares the field. A
self-referential field is one entry counting both directions. Fields sharing
an association table are each listed, since each loses its links. These are
the same links the delete removes (ADR-0010 §6).

### Writes

`POST /models/{identity}/items` (201), `PATCH /models/{identity}/items/{pk}`
(200) and `DELETE /models/{identity}/items/{pk}` (204) respond with the full
`Row` (all visible fields) after the database round trip (a minimal `Row`
for create without view; see Authorization).

- **Permissions:** see Authorization; `can_create` / `can_edit` /
  `can_delete` false ⇒ `403 forbidden` for everyone, checked before the body
  is read.
- **Body:** `Content-Type: application/json` (anything else ⇒ `422` with
  `type: "content_type"`), a JSON object, at most 1 MiB
  (`413 payload_too_large`, also enforced while streaming).
- **Fields:** only fields the generated write schema allows. Create accepts
  writable fields plus `create_only` natural keys; update accepts writable
  fields only (never primary keys). Readonly, excluded, unknown fields ⇒
  `422 validation_error` with `type: "extra_forbidden"`; nothing is written.
  Omitted fields are left untouched (create uses column defaults).
- **Values** (strict, at least as strict as the database):
  - `null` only for nullable fields;
  - strings within the column length and at most 65 535 characters, no NUL;
  - integers as JSON integers or ASCII digit strings, within the column range;
  - floats: finite JSON numbers (no strings or booleans);
  - decimals within precision/scale (strings or numbers). A decimal must fit
    its column's declared precision and scale exactly: no more fraction
    digits than its scale (a `Numeric(p)` without a scale takes none), and
    no more integer digits than p minus the scale. An unconstrained
    `Numeric` takes at most 1000 digits on either side of the point. A zero
    counts too, so `0E+999999` is refused. Otherwise the field gets a 422
    `validation_error`, before any query. This applies to foreign keys as
    well (decimal many-to-many keys are not supported: `register()` refuses
    a many-to-many target whose key is a decimal). MySQL and MariaDB create
    an unconstrained `Numeric` (one without a precision) as
    `DECIMAL(10,0)`, so there it is checked as such: a fraction or an
    eleventh integer digit is a 422 with issue type `value_error` (#179;
    before 1.1.1, MySQL rounded the fraction and refused the eleventh digit
    only in the database). Its `precision` and `scale` in `/meta` stay the
    declared ones (`null`). FastStudio takes the database from the engine
    its sessions use for the model at `register()`. When it cannot tell (a
    `session_maker` without a `bind` or `binds` for the model, or a
    `get_bind()` that fails there), such a column is checked as
    unconstrained and a startup warning says so: on MySQL, bind the session
    maker or declare a precision and scale. A session class whose
    `get_bind()` routes a model to a different database at request time
    than at `register()` gets the check of the database seen at
    `register()`;
  - booleans: `true`/`false` only;
  - enums: member names;
  - dates and datetimes: ISO 8601 strings only (no timestamps). A naive column
    rejects timezone-aware values; a timezone-aware column treats naive values
    as UTC and converts aware values to UTC before writing (SQLite and MySQL
    `DATETIME` store no offset, so a value read back from them is UTC);
  - UUIDs: canonical `8-4-4-4-12` form;
  - JSON: finite numbers, integers within ±(2^53 − 1), no NUL in strings or keys.
    Integers beyond ±(2^53 − 1) are *read* as strings (see Rows), so saving
    such a JSON value from the UI stores them as strings.
- **Foreign keys:** a non-null value must reference an existing row, else
  `422` with `type: "foreign_key"`. A value that fits the foreign-key
  column but not the target's key column gets the same `422`, without
  querying the target, as it cannot equal a stored key: a decimal with more
  fraction digits than the target's scale or more integer digits than its
  precision allows (#181), an integer outside the target's portable integer
  range (16, 32 or 64 bits, as for `min_value`/`max_value`; for MySQL's
  `SMALLINT`, `INT` and `BIGINT UNSIGNED`, the unsigned range of the same
  width, although `/meta` still publishes the signed range; `TINYINT` and
  `MEDIUMINT` count as 32-bit) or `Numeric` digits, a decimal that is not
  a whole number within an integer key's range, or a string longer than
  the target's `String(n)` (#191). A
  registered target's unconstrained `Numeric()` key counts as the
  `DECIMAL(10,0)` that MySQL and MariaDB store (#179). When the target model has
  `visible_rows`, a new or changed value must also be a row the admin may see
  (same `422`); sending back the stored value is never refused for that.
- **Delete:** refused with `409` while an ORM `relationship()` the delete
  would touch still has related rows: one-to-many, many-to-many, or
  many-to-one with a `delete` cascade. This keeps ORM cascades from changing
  rows of other models; database foreign-key rules also give `409`.
- **Account safety** (ADR-0009): when the auth backend's user model is
  registered (`ModelUserBackend`), an admin cannot change their own sign-in
  flags (`is_active` / `is_admin` as configured) to a different value or delete
  their own row (`409 self_lockout`; re-sending the current values is fine),
  and no write may remove the last active admin (`409 last_admin`, checked in
  the write's transaction). Nothing is written when a write is refused.
  Registering another mapping of the user model's table (a base class or a
  second class on the same table) fails at startup. Custom `AuthBackend`s are
  not covered unless they implement the guard capability (public in v0.2).
- **Protected accounts** (from 1.1, ADR-0031 §2; `protected_usernames`, or a
  guard's `protected_accounts`): `409 protected_account`, with nothing
  written, for an update of a protected account (any field, flag, group or
  permission), its delete, a `delete_selected` that selects it (the whole
  request), and a create, update or delete of any record that adds or
  removes a many-to-many link to it, from either side (deleting a group it
  belongs to included). Checked on the stored rows before anything changes
  (creates and updates after the escalation rules; deletes before their
  links are removed, once for a whole `delete_selected`), so renaming it out
  of the list is refused too. Editing the permissions of a group it belongs to
  is allowed. When the guard's check fails (it raises, or answers something
  that is not a collection of strings) the write is `500` and nothing is
  written.
- **Many-to-many fields:** a write replaces the whole set with the sent list
  of keys (`[]` clears it), in the same transaction as the rest of the write.
  Links to targets the admin may not see (`visible_rows`) are kept. It is
  refused with `422` when:
  - a key does not exist, or a key the write adds is outside the target's
    `visible_rows` (`type: "foreign_key"`). So is a key the association
    table's column cannot hold (an integer outside its portable range, a
    string longer than its `String(n)`), without inserting it (#191);
  - a key is repeated (`value_error`) or has the wrong type;
  - there are more than `max_items` keys (`too_long`);
  - the record already has more links than `max_items` (`truncated`);
  - the field is readonly (`extra_forbidden`), or the value is `null`.

  The record's row is locked (`SELECT ... FOR UPDATE`; a no-change `UPDATE` on
  SQLite) and the current links are read with a locking read, so concurrent
  link writes to the same record are serialized: they never merge and never
  store a duplicate pair. This is tested on SQLite, PostgreSQL (READ
  COMMITTED, SERIALIZABLE) and MySQL 8.4 (REPEATABLE READ, READ COMMITTED,
  SERIALIZABLE); MariaDB is not tested. **Exception:** under PostgreSQL REPEATABLE READ concurrent link edits of
  one record may merge (tested, documented in configuration.md). Under
  SERIALIZABLE the second writer gets `409 conflict`.
  Only missing links are inserted. A lost race (a foreign-key violation, a
  duplicate pair written by other code when the association table has a
  unique pair, or a serialization failure) is `409 conflict`, never `500`.
- **Delete and many-to-many links (ADR-0010 §6):** deleting a record first
  removes the links of its opted-in many-to-many fields, and of opted-in
  fields of other registered models pointing at it, in the same
  transaction. Relationships that are not opted in keep the rule below
  (`409` while they have related rows).
- **Database errors:** integrity errors ⇒ `409 conflict`; a write that loses
  a lock or snapshot race to a concurrent request (SQLite busy/locked,
  serialization failure, deadlock), or updates a row another request deleted
  meanwhile ⇒ `409 conflict`; data errors (value
  rejected by the database) ⇒ `422` with `type: "database"`; anything else
  ⇒ `500`. The transaction is rolled back; no SQL or values are returned or
  logged by FastStudio.

## Shapes

```jsonc
// Row (many_labels and truncated: detail rows only, else empty;
// account_protected: from 1.1, false except on protected accounts)
{ "pk": "42", "data": { "email": "a@b.c", "team_id": 3, "tags": [1, 2] },
  "labels": { "team_id": "Core" }, "many_labels": { "tags": { "1": "news", "2": "tech" } },
  "truncated": [], "account_protected": false }

// ListResponse
{ "items": [Row], "total": 120, "page": 1, "page_size": 25 }

// MetaResponse
{
  "schema_version": "1", "version": "0.1.0", "title": "FastStudio", "show_powered_by": true,
  // The most records one action may run on: the SPA limits its selection to it.
  "max_action_keys": 100,
  // The most rows one export may hold (ADR-0022).
  "max_export_rows": 10000,
  "user": { "id": "1", "username": "admin" },
  "models": [{
    "identity": "users", "name": "User", "name_plural": "Users", "icon": "users",
    // Every key column, in key order; one entry unless the key is composite.
    "pk_field": "id", "pk_fields": ["id"],
    "list_display": ["id", "email"], "search_fields": ["email"],
    // kind: boolean, choice, relation (the target is the field's `relation`),
    // date_range, datetime_range, number_range; `choices` only for `choice`.
    "list_filter": [{ "field": "is_active", "kind": "boolean", "choices": [] },
                    { "field": "team_id", "kind": "relation", "choices": [] }],
    "ordering": ["-created_at"], "sortable_fields": ["id", "email", "created_at"],
    "page_size": 25,
    "permissions": { "view": true, "create": true, "edit": true, "delete": false },
    // Actions this admin may run (ADR-0015); placement "bulk", "row" or "both".
    "actions": [{ "name": "publish", "label": "Publish", "placement": "both",
                  "confirm": "Publish them?", "destructive": false }],
    // Related panels (ADR-0021) and the export formats this admin may use
    // now (ADR-0022; empty when export is off or not permitted).
    "related": [], "export_formats": ["csv"],
    "fields": [FieldMeta],
    // Only on the model that holds the admins' accounts (ADR-0009), else null.
    // On the record whose pk equals user.id these fields are read-only and the
    // record cannot be deleted (the server answers 409 self_lockout).
    // admin_flag: the superuser-like flag only an admin holding every
    // permission may change (403 otherwise); null when not shown.
    "account": { "protected_fields": ["is_active", "is_admin"], "admin_flag": "is_admin",
                 "set_password": false }
  }],
  // Dashboard widgets this admin may see (ADR-0024); [] without widgets.
  "dashboard": [WidgetMeta]
}

// FieldMeta
{
  "name": "team_id", "label": "Team", "type": "foreign_key",
  "nullable": true, "required": false, "readonly": false, "create_only": false,
  "primary_key": false, "default": null, "has_default": false,
  "max_length": null, "min_value": -2147483648, "max_value": 2147483647,
  "choices": null,
  "relation": { "target_identity": "teams", "target_field": "id", "value_type": "integer" },
  "timezone": null, "precision": null, "scale": null, "help_text": null,
  "widget": null
  // max_items: many_to_many fields only (the key limit), null otherwise
  // upload: file and image fields only, { "max_bytes": 10485760, "accept": null }, else null
}
```

## Forward compatibility

`schema_version` stays `"1"` while changes are additive (ADR-0011): new keys
and new `FieldType` values may appear. Clients must ignore keys they do not
know and treat an unknown `FieldType` as `unsupported` (read-only text).
They skip dashboard widgets whose `kind` they do not know, and ignore
unknown `chart_kind`, `bucket` and `aggregate` values, unknown
`ValidationIssue.type` values and unknown `UploadMeta.accept` entries:
new values of these may appear under `"1"`. The same holds for these open
sets (ADR-0030 §2): clients ignore an `export_formats` entry they do not
know, skip a list filter whose `FilterMeta.kind` they do not know, and skip
an action whose `ActionMeta.placement` they do not know. A new error `code` may appear
for a new failure mode: clients handle a `code` they do not know by the
response's HTTP status.
Removing or renaming a key, or changing its meaning, requires `"2"`; from
1.0 such a change ships only in a major release, under a new `/api/v2`
path (ADR-0029 §1.2).

## Errors

Every error response, including 404 and 500, has this body:

```json
{ "error": { "code": "validation_error", "message": "Invalid input.", "details": [ { "loc": ["email"], "msg": "...", "type": "string_too_long" } ] } }
```

`details` is a list of `{loc, msg, type}` for `validation_error` and `null`
for every other code. It never contains submitted *values*; `loc` may contain
client-supplied field names (e.g. an unknown body key), truncated to 64
characters, and at most 50 issues are returned.

| Status | `code` | When |
|---|---|---|
| 400 | `invalid_query` | bad list parameter / non-allowlisted field; also the code of any other 4xx status that has no code of its own |
| 401 | `not_authenticated` | missing, tampered, expired or revoked session |
| 401 | `invalid_credentials` | login failed (always "Invalid username or password.") |
| 403 | `csrf_failed` | missing/invalid CSRF token or cross-origin request |
| 403 | `forbidden` | action disabled by `can_create` / `can_edit` / `can_delete`, refused by a permission hook, or an escalation rule (see Authorization) |
| 403 | `out_of_scope` | the create or update would leave the record (or a linked target) outside what the admin may see (`visible_rows`); nothing was changed |
| 404 | `not_found` | unknown model identity, field or primary key; any unknown `/api/*` path (never the SPA) |
| 405 | `method_not_allowed` | wrong method on an API route, or a non-GET request to a UI path |
| 409 | `conflict` | database integrity error or lost lock race with a concurrent write (no SQL in the message) |
| 409 | `action_refused` | the action refused to run (`ActionRefused`); the message explains why, nothing was changed |
| 409 | `self_lockout` | the signed-in admin tried to change their own sign-in flags or delete their own account; or host code inside a write raised `WriteRefused("self_lockout", ...)` |
| 409 | `last_admin` | the write would leave no active admin; or host code inside a write raised `WriteRefused("last_admin", ...)` |
| 409 | `protected_account` | (from 1.1, ADR-0031 §2) the request would change a protected account: create, update, delete, the actions route (`delete_selected`), set password, or, signed in as one, `POST /auth/password` and `POST /auth/sign-out-everywhere`. Raised by FastStudio only; not a `RefusalCode` |
| 413 | `payload_too_large` | request body over 1 MiB, or an upload over its field's `max_bytes` |
| 422 | `validation_error` | body failed validation, including unknown/readonly/excluded fields |
| 422 | `export_too_large` | an export would hold more than `max_export_rows` rows; the message states the cap |
| 429 | `rate_limited` | too many login or password-change attempts (`POST /auth/login`, `POST /auth/password`; `Retry-After` header set); (from 1.1, ADR-0031 §3, only with `write_rate_limiter` or `export_rate_limiter`) too many writes (create, update, delete, the actions route, upload, set password) or exports from one client (`Retry-After` header set); or an export or upload of the same admin is still running (no `Retry-After`) |
| 503 | `service_unavailable` | the server-side session store (`session_store`, ADR-0017) or a shared rate limiter (`RateLimiterUnavailable`, ADR-0018: sign-in and the password routes; from 1.1, ADR-0031 §3: the write routes and the export route when their limiter is set), or the upload storage (`StorageUnavailable`, ADR-0023: the upload and download routes) cannot be reached; logout still clears the session cookie |
| 507 | `storage_full` | (from 1.1, ADR-0031 §4) the upload route only: the storage's quota is reached (`StorageFull`, from `LocalStorage(quota_bytes=...)` or a host storage's own quota); nothing of the upload is kept |
| 500 | `internal_error` | unexpected error (details logged server-side only), including a `WriteRefused` raised outside a write or by an audit sink, or one whose code is not `last_admin` or `self_lockout`, and an account guard whose `protected_accounts` raised or answered something other than a collection of strings |

`WriteRefused` is honoured, as a `409` with the host's code and plain-text
message, only from host code that runs inside a write: the account guard
and its post-write check, actions, `AccountManager.set_password` and
`rotate_session_token`. The write is rolled back. An audit sink cannot
refuse a write: its exceptions are caught, and the change is rolled back
because the audit fails closed (ADR-0016). The host's message is plain
text, capped in length, with control and format characters removed.

No `503` carries `Retry-After`: the length of an outage is unknown.
Before a response starts, an unreachable upload storage is a `503`; once a
download or an export has started streaming, a failure aborts the response
instead, so clients treat an incomplete body as a failure.

## Type mapping

Resolution order: single-column `ForeignKey` first, then `isinstance` on the
column type (`TypeDecorator.impl` unwrapped), most specific first.

| SQLAlchemy | `type` | Wire format | Input validation | Widget | Cell |
|---|---|---|---|---|---|
| single-column `ForeignKey` to the target's single-column primary key | `foreign_key` | target PK value | the FK column's own type (`relation.value_type`) | async combobox | label |
| `relationship()` over a plain association table, listed in `ModelAdmin.many_to_many` | `many_to_many` | list of target PK values | each key like the target PK; distinct; at most `max_items` | searchable multi-select | not listable |
| `String(n)`, `Unicode` | `string` | string | `max_length=n` | text input | text |
| `Text`, `UnicodeText` | `text` | string | – | textarea | truncated |
| `Integer`, `SmallInteger`, `BigInteger` | `integer` | number | strict int | number | right-aligned |
| `Float`, `Double`, `Numeric(asdecimal=False)` | `float` | number | finite float | number | right-aligned |
| `Numeric` | `decimal` | string in plain positional notation (`"10000"`, not `"1E+4"`; requests may use either) | `Decimal` | decimal text | right-aligned |
| `Boolean` | `boolean` | boolean | strict bool | switch | icon |
| `Date` | `date` | `YYYY-MM-DD` | date | date picker | date |
| `DateTime` | `datetime` | ISO 8601 | datetime | datetime-local | datetime |
| `Enum` (Python enum or strings) | `enum` | member name (string enums: the string) | one of names | select | badge |
| `JSON`, `JSONB` | `json` | any JSON | JSON value | JSON editor | code |
| `Uuid`, `postgresql.UUID` | `uuid` | string | UUID | text | monospace |
| `String(n >= 133)`, `Text` listed in `ModelAdmin.uploads` (ADR-0023) | `file` or `image` | `{"name": str}` or `null`; written as an upload token | a token for this admin, model and field | file input | name, linked to the download |
| `Time` with the opt-in `fields.TIME` adapter (ADR-0019; not `timezone=True`) | `time` | `HH:MM[:SS[.ffffff]]` | time without a timezone | time picker | text |
| `Time` (without `TIME`), `Interval`, `LargeBinary`, `PickleType`, `ARRAY`, value-converting custom types, dialect-dependent types (`with_variant`, a `TypeDecorator` whose `load_dialect_impl` loads a different type on some dialect; see [configuration](configuration.md#modeladmin-options)), anything else | `unsupported` | `str(value)` | read-only | read-only text | text |

A `decimal` value, and a `decimal` primary key in `pk` and in URLs, is written
in plain positional notation whatever the database driver returns (asyncpg
gives `Decimal('1E+4')` for `10000`). A value with more than 1000 digits
before or after the point, which only an unconstrained `Numeric` on SQLite can
hold, keeps the short exponent form so a response stays small.

Custom `TypeDecorator`s (and direct subclasses of built-in types) are
classified by their base type **only if they do not convert values**: no
override of `process_bind_param`, `process_result_value`, `bind_processor`,
`result_processor`, `bind_expression` or `column_expression`;
converting decorators (e.g. JSON stored in a VARCHAR, encrypted columns) are
`unsupported` because their Python type may differ from the storage type.
SQLAlchemy's emulated types (`Interval`, `PickleType`) are `unsupported` too.
A foreign key whose own column type is `unsupported` is `unsupported` (no
relation).

**Field adapters** (`Admin(field_adapters=...)`, ADR-0019) are consulted
first, for every column that is not a primary or foreign key: a matching
adapter gives the column one of the types above (its `field_type`), with
the adapter's `max_length`, `min_value`, `max_value` and `choices`, and no
published `default`. `FieldMeta.widget` names a `ModelAdmin.widgets` hint
(`textarea`, `email`, `url`, `tel`, `color`, `radio`, `code`) or is null;
clients render unknown values with the type's default widget.

### Field flags

| Flag | Rule |
|---|---|
| `label` | `column_labels[field]`, else humanized attribute name (`created_at` → "Created at", relation `team_id` → "Team", `id` → "ID") |
| `nullable` | `Column.nullable` |
| `has_default` | the column has a Python `default` or a `server_default` |
| `default` | only for scalar Python defaults, in wire format (enum → member name, `decimal` and `Decimal`/dates/UUID → string). `null` for callables, server defaults, `unsupported` fields and fields with sensitive-looking names. **Published defaults are visible to every admin; do not put secrets in column defaults.** |
| `readonly` | in `readonly_fields` ∨ maintained by the database or SQLAlchemy (autoincrement, `Identity`, `Computed`, `Sequence`, `FetchedValue` server default, `onupdate`/`server_onupdate`, joined-inheritance subclass PK, polymorphic discriminator, `version_id_col`) ∨ `unsupported` ∨ a primary key that is not `create_only` |
| `create_only` | natural primary keys only: a PK with no default that is not generated (e.g. `code: String(2)`). Accepted on create, never on update. A PK with a default (`uuid4`) is `readonly`: clients never choose it. |
| `required` | not nullable ∧ no default ∧ not generated/managed ∧ not readonly |
| `min_value`, `max_value` | `integer` fields (adapted fields: the adapter's values): portable ranges for `SmallInteger` (16-bit), `Integer` (32-bit), `BigInteger` (64-bit). The same ranges bound integer keys in URLs, so a plain `Integer` primary key above 2^31 − 1 (possible on SQLite) is not addressable: declare it `BigInteger` |
| `max_length` | `String(n)` length (`null` for upload fields), else `null`; adapted string/text fields: the smaller of the adapter's and the stored column's length |
| `choices` | enums: `[{value, label}]`, value = member name, label humanized (`IN_PROGRESS` → "In progress"); adapted fields: the adapter's `(value, label)` pairs |
| `relation` | single-column many-to-one foreign keys **to the target table's single-column primary key** only: `{target_identity, target_field, value_type}`; `target_identity` is `null` when the target model is not registered. Composite foreign keys and foreign keys to non-key columns are plain values. A foreign key to a table missing from the metadata is a `ConfigurationError`. |
| `timezone` | `DateTime(timezone=True)` → `true`; other datetimes (adapted ones included) `false`; non-datetimes `null` |
| `precision`, `scale` | `decimal` fields only: the column's own |
| `help_text` | `ModelAdmin.help_texts` in the request locale, else the column `comment` (many-to-many fields: `help_texts` only); **published to the browser** |
| `upload` | file and image fields: `{max_bytes, accept}` from `Upload` (ADR-0023); `null` otherwise |
| `widget` | `ModelAdmin.widgets` hint (ADR-0019): `textarea`, `email`, `url`, `tel`, `color`, `radio`, `code`, or `null` for the type's default; clients treat unknown values as `null` |

`exclude`d fields never appear in metadata, responses or accepted input.
