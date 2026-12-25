# ADR-0032: Relation and range list filters

- Status: Proposed (docs/plans/v1.1.md, M74)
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
- A foreign key may be named by its column (`customer_id`) or by its
  relationship (`customer`). The filter field is the name you give.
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
- **Ranges:**
  - Either bound may be left out, and both are inclusive.
  - `gte` greater than `lte` is refused.
  - The key `filter[f]` with no bound is refused for range kinds.
  - Numbers:
    - parsed as `Decimal`, so there is no float rounding on the server;
    - must be finite, at most 40 characters, no exponent;
    - an integer column refuses fractions;
  - Dates: ISO `YYYY-MM-DD` only.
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
  - This is the only permission change in this ADR. It accepts more, so it
    is additive. It reveals only labels of target rows the user may view
    anyway.
- **Selected label.**
  - The endpoint gains an optional `value` parameter, which returns that
    one choice. It is subject to the same scope, and to `404` when the row
    is out of scope.
  - The SPA uses it to label a selected value after a reload.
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
