# ADR-0032: Relation and range list filters

- Status: Accepted (2026-12-25, maintainer approval of PR #162 at
  `e528723`, after the M74 architect review, docs/plans/v1.1.md)
- Date: 2026-12-25
- Issue: #141

## Context

In 1.0, `ModelAdmin.list_filter` accepts only these:
- boolean and enum columns;
- adapters with choices.

Each filter is one `filter[<name>]=<value>` parameter. `filter_conditions`
turns it into an equality test or `IS NULL`.

The filters users ask for most are:
- "orders of this customer": a foreign key;
- "created between": a date or datetime range;
- "price from/to": a number range.

Today they fall back to search, which is also the slow path on large
tables (#150).

## Decision

### 1. Declaring

Declaring a filter does not change: the column's name goes in
`list_filter`. What it accepts now:

| Column | Filter kind (`FilterMeta.kind`) | Parameters |
|---|---|---|
| boolean, enum, adapter with choices | `boolean`, `choice` (unchanged) | `filter[f]=v` |
| many-to-one foreign key to a registered model, single-column key | `relation` (new) | `filter[f]=<target pk>` |
| `Date` | `date_range` (new) | `filter[f][gte]=YYYY-MM-DD`, `filter[f][lte]=...` |
| `DateTime` | `datetime_range` (new) | `filter[f][gte]=<ISO 8601>`, `filter[f][lte]=...` |
| `Integer`, `Numeric`, `Float` | `number_range` (new) | `filter[f][gte]=<number>`, `filter[f][lte]=...` |

Notes on the table:
- **Naming.** A foreign key is named by its visible column
  (`customer_id`), and goes through the same `visible_only` check
  `list_filter` uses today. So a filter is never an oracle on an excluded
  foreign key, and the field has a `FieldMeta` the SPA can read. Naming the
  relationship (`customer`) is not accepted in 1.1; allowing it later is
  additive.
- **`FilterMeta.choices`** stays a required list, and is `[]` for
  `relation` and the range kinds. The SPA finds a relation's target in the
  field's `FieldMeta.relation`.
- Any other column still raises `ConfigurationError` at startup.
- Composite foreign keys are refused (ADR-0020).
- `FilterMeta.kind` is a set clients must already treat as open: they skip
  filter kinds they do not know (ADR-0030, "Forward compatibility"). So
  old clients ignore the new filters, and the contract change is additive.

### 2. Values

Every value is validated like the existing filters and refused with
`400 invalid_query` before any SQL runs:

- **Relation:** the value is parsed with the target's primary-key type,
  like the item route.
  - `null` is accepted if the column is nullable.
  - The query is an equality on the foreign-key column, so it shows only
    rows the user may already see, with values they already see. The
    target row needs no permission or scope check.
- **Parameter keys** are matched by a strict pattern,
  `filter\[([^\[\]]+)\](?:\[(gte|lte)\])?`. Today's `_FILTER_KEY` is
  greedy, so the pattern is tightened.
  - A bound given twice is refused.
  - The key `filter[f]` with no bound is refused for range kinds.
- **Ranges:**
  - Either bound may be left out, and both are inclusive.
  - `gte` greater than `lte` is refused.
  - **Numbers** are at most 40 characters, with no exponent. They are
    converted to the column's Python type and range-checked, so a value
    the driver cannot bind is a `400`, never a `500`:
    - an integer column takes an `int` within its column type's range (the
      introspection `_INT_RANGES`: `SmallInteger`, `Integer`,
      `BigInteger`), and refuses fractions;
    - a `Numeric` column takes a `Decimal`, with no float rounding;
    - a `Float` column takes a finite `float`.
  - **Dates** are ISO `YYYY-MM-DD` only.
  - **Datetimes** are ISO 8601, at most 40 characters.
    - A date-only value is refused for a `datetime_range` bound.
    - The SPA's inputs have minute precision. For "to" it sends the end of
      the selected minute (`hh:mm:59.999999`), or of the selected day, so
      an inclusive bound keeps every row in it.
- **Datetimes follow the write rules** (docs/api-contract.md):
  - **Aware columns** (`DateTime(timezone=True)`): a value with an offset
    is converted to UTC, and a value without one is taken as UTC.
  - **Naive columns:** the value is compared as wall-clock time, and a
    value with an offset is refused.
  - **SPA:** the browser's local time is sent with its offset for aware
    columns, and as-is for naive ones. The docs give a timezone table for
    this.
- **SQL:** bound parameters only, through SQLAlchemy expressions in
  `query/`, the one place list SQL is built. Parameter names come only from
  `list_filter`.
- **Exports** take the same parameters (`parse_export_params` already
  reuses the filter parser).
- **Dashboard `where`** stays equality-only in 1.1.
  - It accepts `relation` values.
  - It refuses range kinds at startup with a clear message.
  - Range `where` is additive later.

### 3. Picking a relation value

- **Values.** The SPA lists values from the existing choices endpoint
  (`GET /models/{identity}/fields/{field}/choices`), which is already
  scoped by `Scope.where(target)` and paged.
- **Permission change.** Today that endpoint requires create or edit
  permission on the model.
  - For a field in `list_filter`, view permission on the model is now
    enough.
  - View permission on the target is still required.
  - A user with view permission only, asking about a field that is not in
    `list_filter`, still gets `403`, as before. That keeps the endpoint
    from becoming an oracle on field names.
  - This is the only permission change in this ADR.
    - Some requests that get `403` today get `200` instead. That accepts
      more, so it is additive (ADR-0029 §1.2). This case was weighed and
      accepted.
    - The endpoint's rule is updated in api-contract.md, auth.md and the
      threat model (T4, T9). That is security guidance, so it takes the
      full review path.
- **What the list reveals.** The list applies `Scope.where(target)`,
  exactly as the target's own list route does.
  - It does not apply the object-level view hook (`has_view_permission`
    with an object), which only `retrieve` applies.
  - So a view-only user sees the labels the target's list already shows
    them, and no more. Editors see the same today.
  - T4 records this.
- **Selected label.**
  - The endpoint gains an optional `value` parameter, which returns that
    one choice.
  - It applies the scope and the object-level view hook
    (`allowed(request, target, "view", obj)`).
  - One `404` covers missing, out-of-scope and hidden rows, so it is no
    oracle on keys.
  - The SPA uses it to label a selected value after a reload.
  - Tests cover each case: missing, out of scope, hidden by the hook, and a
    view-only user asking about a field outside `list_filter`.
- **Not public.** Each response is capped and paged as before; no new
  public Python name comes with it.

### 4. Performance (#150)

`docs/performance.md` gains one section:
- a range or relation filter on an indexed column narrows the rows before
  search runs;
- a date range on `created_at`, or a customer filter, is the cheap way to
  search a very large table.

It does not claim that this solves #150: a `LIKE '%term%'` on the
remaining rows is still a scan. #150 stays in v1.2.

## Public API added

- The `list_filter` accepted column types: a documented widening.
- The `FilterMeta.kind` values `relation`, `date_range`, `datetime_range`
  and `number_range`.
- The `filter[f][gte]` and `filter[f][lte]` parameters.
- The choices endpoint's `value` parameter, and view-only access for
  filter fields.

The contract baseline test allows each of these as additive.
`schema_version` stays `"1"`. No new Python name.

## Alternatives considered

- **A free-form `filter[f]=10..20` syntax.** Rejected: it is ambiguous for
  dates with offsets and negative numbers.
- **A new filter endpoint for relation values.** Rejected: the choices
  endpoint already has the scope, paging and labels; one parameter and one
  permission rule are smaller.
- **Ranges in dashboard `where`.** Deferred: `where` is checked at startup
  against static values, and ranges there need a design for "last 30
  days".

## Erratum (M79, 2026-12-29)

Approved by the maintainer on 2026-12-29 (this PR), after the M79 architect
review.

**§1, relation row.** "Many-to-one foreign key to a registered model" is
replaced by "many-to-one foreign key to a single-column primary key". The
target does not need to be registered. `register()` cannot check it,
because the target may be registered later, and checking it would make
startup depend on registration order. The target is resolved per request,
like `FieldMeta.relation`. If the target is not registered, or the admin may
not view it, the filter still works on key values (`filter[f]=<key>`), but
the SPA offers no picker (the choices endpoint answers 404 or 403 as
before). This changes nothing for security: the filter compares a visible
column of rows the admin may already see (§2).

**§2, relation values.** "Parsed with the target's primary-key type, like
the item route" is replaced by "parsed with the foreign-key column's own
type and, for integer columns, its range, as writes parse it". That is the
type the comparison binds. A value outside the column's range could never
match, and is refused with `400 invalid_query`. The choices endpoint's
`value` parameter is an item lookup on the target, so it still parses with
the target's primary-key type.

**§1, precedence (clarification).** Where table rows overlap, the 1.0 kinds
come first and are unchanged. A Boolean or Enum column is never a
`relation`, even if it is a foreign key; it keeps its 1.0 kind. Because a
foreign key's field type is `foreign_key`, that kind is `choice` (with no
declared choices) for both. An Enum foreign key fails `register()` in 1.0;
that is a bug, fixed separately (#172), and the fix must keep `choice`. A
field with an adapter is a filter only through the adapter's `supports` and
never gets a range kind.

Contract impact: none beyond §"Public API added". `schema_version` stays
"1".
