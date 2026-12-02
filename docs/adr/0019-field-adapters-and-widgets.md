# ADR-0019: Field type adapters and widget hints

- Status: Proposed (2026-12-02; plan approved for M23 with amendments
  B1–B10, ADR pending architect review and maintainer approval)
- Date: 2026-12-02
- Builds on: ADR-0002, ADR-0003. Plan: docs/plans/v0.3.md

## Context

Column types map to a closed set of wire `FieldType`s
(`introspection/_types.py`). Anything else is `unsupported`: read-only,
shown as text, and left out of writes. This includes `TypeDecorator`s that
convert values, such as encrypted strings, money types or custom JSON.
Hosts cannot fix this without private imports.

The SPA is prebuilt and ships in the wheel (ADR-0002). Its CSP allows only
its own scripts (`script-src 'self'`), so it cannot run host code. The
maintainer decided that v0.3 offers **server-side hints only**: no host
JavaScript, and an unchanged CSP.

## Decision

### Field adapters

1. **`faststudio.fields.FieldAdapter`** is a frozen, keyword-only
   dataclass:
   - `match`: a `TypeEngine` subclass or a `TypeDecorator` class;
   - `field_type`: an existing wire `FieldType`; hosts add no new wire
     types;
   - `to_python(wire_value) -> python_value` and
     `to_wire(python_value) -> wire_value`;
   - optional `FieldMeta` attributes: `max_length`, `min_value`,
     `max_value`, `choices`;
   - `supports: frozenset[Literal["search", "filter", "order"]]`, empty by
     default.
2. **Per admin, not global.** Adapters are passed as
   `Admin(field_adapters=[…])`. They are consulted before the built-in
   mapping (`value_type()`), so an `unsupported` column becomes a normal,
   editable field.
3. **Matching (B4).** A column matches an adapter whose `match` is its type
   class or a base class. The most specific match wins (nearest in the
   MRO). Two adapters with the same `match` is a `ConfigurationError` at
   startup.
4. **Registration rules (B4).** An adapted field in `search_fields`,
   `list_filter` or `ordering`, or a sortable `list_display` column, is
   refused at registration unless the adapter's `supports` declares that
   operation.
   - `search` also requires `field_type` to be `string` or `text`.
   - `filter` also requires `boolean`, or `choices` to be set.
5. **Errors (B4).**
   - A `to_python` error (`ValueError` or `TypeError`) is a `422
     validation_error` whose issue has the field in `loc`. The input value
     is not echoed.
   - A `to_wire` error is logged with the model, field and exception type
     but no value, and the request answers `500`.
6. **Validation.** The write validators of `field_type` run first (length,
   range, strictness), then `to_python`.

### A built-in `time` type

7. **`FieldType "time"`** is added for SQLAlchemy `Time`, unsupported today.
   - Wire form: ISO `HH:MM[:SS[.ffffff]]`, with no timezone.
   - Widget: `<input type="time">`.
   - Additive; older clients show it as `unsupported`.

### Widget hints

8. **`ModelAdmin.widgets = {"bio": "textarea", "site": "url"}`** chooses
   from a closed, built-in set:

   | Widget | For field types | UI |
   |---|---|---|
   | `textarea` | string | multi-line input |
   | `email` | string | `type=email` input; mailto link in lists and detail |
   | `url` | string | `type=url` input; link in lists and detail |
   | `tel` | string | `type=tel` input |
   | `color` | string | colour picker plus hex text |
   | `radio` | enum, boolean | radio group |
   | `code` | text, json | monospace textarea |

   Each choice is validated against the field type at registration. The
   contract gains `FieldMeta.widget` (optional; `null` means the default).
   An unknown value falls back to the default widget, so the contract stays
   forward compatible.
9. **Widgets are UI hints only.** Server-side validation stays per field
   type, plus the adapter's `to_python`. A host that needs "must be an
   email address" validates it in an adapter.
10. **Links are restricted (B3).**
    - The `url` widget renders a link only when the value parses as an
      absolute URL whose scheme is `http` or `https`, compared
      case-insensitively after trimming. Anything else, such as
      `javascript:`, `data:`, `vbscript:`, `JaVaScRiPt:` or relative and
      protocol-relative values, is shown as plain text in list cells, the
      detail view and form previews.
    - The `email` widget produces only `mailto:` links, and only for a
      value without a scheme, `?` or line breaks.
    - Links use `rel="noopener noreferrer"`.
    - The same rule applies to any future widget that produces links.

### Documentation fixes

11. **ADR-0003** gets an amendment: client validation uses the
    hand-written codec (`frontend/src/features/form/codec.ts`), not Zod
    schemas.
12. **The `add-field-type` skill** is corrected: the frontend dispatch is
    the `switch` statements in `FieldInput.tsx`, `codec.ts` and
    `cells.tsx`, not a field registry.

## Alternatives considered

- **Host JavaScript widgets loaded at runtime.** This would change
  ADR-0002, ADR-0005, the CSP and threat model T6, and freeze a frontend
  plugin API. The maintainer deferred it.
- **A global adapter registry.** Two admins in one process could not
  differ, and import order would matter.
- **Letting adapters define new wire types.** The SPA would not know how
  to render them.

## Consequences

- **Public names:**
  - `faststudio.fields` (`FieldAdapter`);
  - `Admin(field_adapters=…)`;
  - `ModelAdmin.widgets`;
  - the `FieldType` value `time`;
  - `FieldMeta.widget`.
- **Tests:**
  - adapter round trips;
  - most-specific matching and the duplicate error;
  - the B4 registration refusals;
  - `422` with `loc` and the `500` without values;
  - widget/type validation;
  - for B3, vitest with `javascript:`, `data:`, mixed-case, relative and
    protocol-relative values, in list cells, detail and forms;
  - the contract regenerated.
