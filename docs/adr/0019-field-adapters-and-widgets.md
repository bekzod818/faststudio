# ADR-0019: Field type adapters and widget hints

- Status: Accepted (2026-12-02, maintainer approval of PR #37, with
  amendments B1–B10 and the M23 review changes)
- Date: 2026-12-02
- Amended 2026-12-06 (maintainer, M33): `max_length` of adapted string
  columns (§1).
- Builds on: ADR-0002, ADR-0003. Plan: docs/plans/v0.3.md

## Context

Column types map to a closed set of wire `FieldType`s
(`introspection/_types.py`). Anything else is `unsupported`: read-only,
shown as text, and left out of writes. That includes `TypeDecorator`s that
convert values (encrypted strings, money types, custom JSON) and
SQLAlchemy's `Time`. Hosts cannot change this without private imports.

The SPA is prebuilt and shipped in the wheel (ADR-0002), and its CSP allows
only its own scripts. The maintainer decided that v0.3 offers
**server-side hints only**: no host JavaScript, and the CSP stays unchanged.

## Decision

### Field adapters

1. **`faststudio.fields.FieldAdapter`** is a frozen, keyword-only
   dataclass with these fields:
   - `match`: a `TypeEngine` subclass or `TypeDecorator` class.
   - `field_type`: an existing wire `FieldType`. Allowed values are
     `string`, `text`, `integer`, `float`, `decimal`, `boolean`, `date`,
     `datetime`, `time`, `enum`, `json` and `uuid`.
     - `foreign_key`, `many_to_many` and `unsupported` are refused.
     - `enum` requires `choices`.
   - `to_python(value) -> python_value`: receives the value *already
     validated* as `field_type` by the built-in strict validators (length,
     range, strictness) and returns what the column stores.
   - `to_wire(python_value) -> wire_value`: the reverse.
   - `max_length`, `min_value`, `max_value`, `choices`: optional `FieldMeta`
     attributes. For an adapted string column the published and enforced
     `max_length` is the smaller of the adapter's and the column's
     (amended 2026-12-06, maintainer, M33).
   - `supports`: a `frozenset[Literal["search", "filter", "order"]]`, empty
     by default.
   - `accepts`: an optional `Callable[[TypeEngine[Any]], bool]`, a
     per-column predicate. When it returns False the adapter does not
     apply to that column, which keeps its built-in mapping.
2. **Per admin, not global.** Adapters are passed as
   `Admin(field_adapters=[…])`. They are consulted before the built-in
   mapping (`value_type()`), so an `unsupported` column becomes a normal
   field.
3. **Adapters never apply to primary-key or foreign-key columns.** Those
   keys flow through URL parsing, labels and M2M link tables, which an
   adapter cannot reach. Such columns keep the built-in mapping, so a broad
   adapter such as `match=String` does not break models with string keys.
   Naming a key column in an adapter-only option, such as `widgets` with a
   widget its built-in type does not allow, is an ordinary registration
   error.
4. **Matching (B4).** A column matches an adapter whose `match` is its type
   class or a base class of it. The most specific match wins, nearest in
   the MRO. Two adapters with the same `match` is a `ConfigurationError` at
   startup.
5. **Registration rules (B4).** An adapted field is refused in
   `search_fields`, in `list_filter`, and in `ordering` or as a sortable
   `list_display` column, unless the adapter's `supports` declares that
   operation.
   - `search` also requires `field_type` to be `string` or `text`.
   - `filter` also requires `boolean`, or `choices` to be set.
6. **Errors (B4).**
   - **`ValueError` or `TypeError` from `to_python`** gives a
     `422 validation_error` whose issue has the field in `loc`. The input
     value is not echoed. A `TypeError` raised inside a pydantic validator
     is not converted automatically, so FastStudio wraps it.
   - **Any other exception from `to_python`** gives `500`.
   - **Any exception from `to_wire`** gives `500`.
   - The `500` cases are logged with the model, field and exception type,
     but never the value.
7. **Audit.** Adapters that decrypt values put plaintext into audit
   `changes` (ADR-0016). The docs recommend listing those fields in
   `audit_redact`.

### `time` as an opt-in built-in

8. **`FieldType "time"`** is added (additive; older clients show it as
   `unsupported`).
   - **Wire form:** ISO `HH:MM[:SS[.ffffff]]`, without a timezone.
   - **Widget:** `<input type="time">`.
   - **Opt-in.** `faststudio.fields.TIME` is a ready-made adapter for
     SQLAlchemy `Time` columns. It is **not applied by default**: an
     existing `Time` column stays read-only (`unsupported`) until the host
     adds `TIME` to `field_adapters`. This keeps "no behaviour change on
     upgrade".
   - `TIME`'s `accepts` predicate returns False for `Time(timezone=True)`,
     so such columns stay `unsupported`.

### Widget hints

9. **`ModelAdmin.widgets = {"bio": "textarea", "site": "url"}`** chooses
   from a closed, built-in set:

   | Widget | Field types | UI |
   |---|---|---|
   | `textarea` | string | multi-line input |
   | `email` | string | `type=email` input; a mailto link in lists and detail |
   | `url` | string | `type=url` input; a link in lists and detail |
   | `tel` | string | `type=tel` input |
   | `color` | string | colour picker plus hex text |
   | `radio` | enum, boolean | radio group |
   | `code` | text, json | monospace textarea |

   - Each choice is validated against the field type at registration.
   - The contract gains `FieldMeta.widget` (optional; `null` means the
     default).
   - An unknown value falls back to the default widget, so the contract
     stays forward compatible.
10. **Widgets are UI hints only.** Server validation stays per field type,
    plus the adapter's `to_python`. A host that needs "must be an e-mail
    address" validates it in an adapter.
11. **Link rules (B3).**
    - **URL widget.** The value is parsed with the WHATWG URL parser
      (`new URL(value)`, no base). A link is rendered only when parsing
      succeeds and `protocol` is exactly `http:` or `https:`.
      - The link uses the normalized `url.href`, never the raw string, and
        carries `rel="noopener noreferrer"`.
      - Anything else is shown as plain text in list cells, the detail
        view and form previews.
      - Tests cover `javascript:`, `data:`, `vbscript:`, mixed case
        (`JaVaScRiPt:`), leading C0 controls and spaces, a tab or newline
        inside the scheme (`java\tscript:`), `https:\\host`, an
        entity-encoded scheme (`&#106;avascript:`), and relative and
        protocol-relative values.
    - **Email widget.** A link is rendered only for a strict addr-spec:
      exactly one `@`, and no whitespace, control characters, `?`, `#`,
      `%`, `,`, `;`, `:`, `/` or `\`. The `href` is `mailto:` followed by
      the percent-encoded value. Header injection through `%0D%0A` is
      impossible because `%` is refused.
    - **Color widget.** The value is used in a style only if it matches
      `^#[0-9a-fA-F]{6}$`; otherwise it is shown as text.
    - The same rules apply to any future widget that produces links.

### Documentation fixes

12. **ADR-0003** gets an amendment: client validation is the hand-written
    codec (`frontend/src/features/form/codec.ts`), not Zod schemas.
13. **The `add-field-type` skill** is corrected: the frontend dispatches
    with `switch` statements in `FieldInput.tsx`, `codec.ts` and
    `cells.tsx`; there is no field registry.
14. **docs/architecture.md** no longer promises a "public registry".

## Alternatives considered

- **Host JavaScript widgets loaded at runtime.** This would change
  ADR-0002, ADR-0005, the CSP and threat model T6, and freeze a frontend
  plugin API. The maintainer deferred it.
- **A global adapter registry.** Two admins in one process could not
  differ, and import order would matter.
- **Letting adapters define new wire types.** The SPA would not know how to
  render them.
- **`time` on by default.** Read-only `Time` columns would become editable
  on upgrade.

## Consequences

- **Public names:**
  - `faststudio.fields`: `FieldAdapter`, `TIME`;
  - `Admin(field_adapters=…)`;
  - `ModelAdmin.widgets`;
  - the `FieldType` value `time`;
  - `FieldMeta.widget`.
- **Security sign-off.** M30 needs one, because of the B3 link rules.
- **Tests:**
  - adapter round trips;
  - allowed field types;
  - key columns keep the built-in mapping under a broad adapter;
  - `accepts` (including `Time(timezone=True)` under `TIME`);
  - most-specific matching and the duplicate-adapter error;
  - the B4 registration refusals;
  - the error mapping, including the wrapped `TypeError`, with no values in
    logs;
  - `time` stays read-only without `TIME`;
  - widget/type validation;
  - the B3 vitest list above, in list cells, detail and forms;
  - the contract is regenerated.
