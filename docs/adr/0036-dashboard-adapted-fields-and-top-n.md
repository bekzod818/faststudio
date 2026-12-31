# ADR-0036: Dashboard widgets over adapted fields, and charts without "Other"

- Status: Proposed (2027-01-01, docs/plans/v1.2.md, M89)
- Date: 2027-01-01
- Issue: #142
- Builds on: ADR-0019 (field adapters), ADR-0024 (dashboard widgets)

## Context

Two things stop the Silk Road demo from showing its money and its best
sellers on the dashboard:

1. **Adapted fields are refused** in widgets (ADR-0024 §2). A money type
   stored as integer minor units behind a `FieldAdapter` cannot be summed,
   so "Revenue" is impossible.
2. **"Top N" charts are drowned by "Other".** "Top products by units
   sold" is already expressible: `Chart(OrderItem, ..., group_by=
   "product_id", aggregate="sum", field="quantity", limit=10)` groups by a
   foreign key (ADR-0024 §1). But for `count` and `sum` the rest is summed
   into one "Other" point (§6), which in a long tail is the tallest bar.

The issue's title also mentions related models. Grouping by a foreign key
already covers "per product". Grouping across a relationship ("per
category of the order line's product") needs joins in widget queries,
with scope on every joined model; this ADR leaves it out (Alternatives).

## Decision

### 1. Adapted fields in aggregates

- `FieldAdapter.supports` accepts a new value, `"aggregate"`. The
  `Operation` literal gains it (widening an accepted set is additive).
- An adapted field may then be the `field` of `Metric` and `Chart` with
  `sum`, `avg`, `min` or `max`, when:
  - the adapter's `supports` contains `"aggregate"`;
  - its `field_type` is `integer`, `float` or `decimal` (for `min`/`max`
    also `date` and `datetime`);
  - the column's own SQL type is numeric (date or datetime for
    `min`/`max`), checked at `register()`.
- **SQL** aggregates the stored values, as for any column. **The result**
  goes through the adapter's `to_wire`, then through ADR-0024 §5's
  number rules for the adapter's `field_type`. `sum` of no rows passes
  the stored zero through `to_wire`.
- **What the host asserts** by declaring `"aggregate"`: `to_wire` of a
  sum is the sum of `to_wire`s (a linear mapping such as minor units to
  a decimal amount), and it is monotonic for `min`/`max`. An encrypting
  or non-linear adapter must not declare it. The docs say so; FastStudio
  cannot check it.
- **Errors:** an exception from `to_wire` on an aggregate is a `500`,
  logged without the value (ADR-0019 §6).
- Adapted fields still cannot be `group_by` fields (no change).

### 2. Charts without the "Other" point

- `Chart(..., other: bool = True)`, keyword-only. `True` keeps today's
  behaviour.
- With `other=False`, for category groups, the rest is dropped for every
  aggregate and `truncated` is `true` when anything was dropped, as for
  `avg`/`min`/`max` today. No point has `other: true`.
- For date buckets `other` has no effect; `other=False` with a date
  `group_by` is a `ConfigurationError` (it would read as a promise it
  cannot keep).
- **Contract:** no change. `WidgetData` already carries `truncated` and
  per-point `other`.

## Public API added

- `"aggregate"` in `FieldAdapter.supports` (`faststudio.fields`);
- `Chart(other=...)` (`faststudio.dashboard`).

## Alternatives considered

- **Relationship paths in `group_by` and `field`** (`"product.category"`).
  Every joined model would need its own `visible_rows` and view
  permission applied in the widget query, and labels for the joined
  field. A larger change; a later ADR if users ask.
- **Aggregating `to_wire` values in Python.** Loads every row; a
  dashboard over a large table would be unusable.
- **A per-adapter aggregate hook** (`FieldAdapter.aggregate_sql`). Host SQL
  in FastStudio's query layer; the linearity assertion is simpler and
  keeps SQL in `query/`.
- **Changing the default to `other=False`.** Changes what existing
  dashboards show.

## Consequences

- Money and similar adapted numbers can appear in metrics and charts.
- "Top N" charts show only the top N.
- `tests/stability` pins the new literal value and the new keyword.
- docs/dashboard (and the field adapter guide) document the linearity
  rule.
