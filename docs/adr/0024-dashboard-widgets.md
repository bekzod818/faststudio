# ADR-0024: Dashboard widgets

- Status: Accepted (2026-12-11, maintainer approval of PR #65, after the
  M42 architect review, docs/plans/v0.5.md §8); amended in M46
  (2026-12-13, maintainer approval), see "Amendment (M46)"
- Date: 2026-12-11
- Builds on: ADR-0003, ADR-0006, ADR-0011, ADR-0014, ADR-0019, ADR-0020,
  ADR-0021. Plan: docs/plans/v0.5.md

## Context

The dashboard (`/`) lists the registered models and nothing else. Admins
ask for the numbers they check every day: how many orders are paid, the
latest sign-ups, revenue per month. Hosts must not need to write frontend
code (ADR-0003), the SPA runs no host JavaScript under its strict CSP
(ADR-0006), and every row FastStudio reads goes through the scoped query
builders (ADR-0014).

The maintainer decided (2026-12-11):
- built-in widget kinds, declared in Python, with data computed by
  FastStudio through the scoped query builder (no host data functions);
- charts are drawn by FastStudio's own small SVG components, with no chart
  library.

## Decision

### 1. Declaration

`Admin(dashboard=[...])`, default `()`, at most 24 widgets, takes widgets
from the new public module `faststudio.dashboard`. Every argument after
`title` is keyword-only, so the API can grow.

- `Metric(model, title, *, aggregate="count", field=None, where=None)`:
  one number: the count of rows, the `sum` or `avg` of a numeric field, or
  the `min` or `max` of a numeric, date or datetime field.
- `RecentRecords(model, title, *, ordering, fields=None, limit=5)`: the
  first `limit` rows (1 to 20) in `ordering`, each linking to its record;
  `fields` defaults to the model's `list_display`.
- `Chart(model, title, *, group_by, bucket=None, aggregate="count",
  field=None, where=None, kind="bar", limit=12)`: one series.
  - `group_by` is an enum, boolean or foreign-key field (categories), or a
    date or datetime field with `bucket` `"day"`, `"week"` or `"month"`.
  - `kind` is `"bar"` or `"line"`; `"line"` needs a date `group_by`.
  - `limit` is the number of buckets (1 to 60) or of categories (1 to 60).

### 2. Validation

There is no "all models registered" moment (ADR-0021, amendment M36), so
validation happens in two places:
- **In each widget's constructor:** everything that does not depend on a
  model: ranges, `kind`, `aggregate` and `bucket` names, combinations
  (`sum`/`avg`/`min`/`max` need `field`; `bucket` needs nothing else).
- **In the `register()` call that registers the widget's model:** the
  fields exist, are not excluded, have no field adapter (ADR-0019) and have
  the right type (numeric for `sum`/`avg`, orderable for `min`/`max`, the
  group types above); `ordering` uses the model's sortable fields; `where`
  keys are in the model's `list_filter`; `fields` follow `list_display`'s
  rules. A failure is a `ConfigurationError` from that `register()`.
- A widget whose model is never registered is left out of `/meta`, its
  route answers `404`, and a warning is logged once at the first `/meta`.
- The widget list is stored on the `Admin` before backend capabilities
  register their own admins (`register_admins`), so widgets on contrib
  models are validated too.

### 3. `where`

A static filter: a mapping of field name to one wire value, each validated
like a `list_filter` value, combined with AND. It is fixed in code; no
request input reaches it. Example: `where={"status": "PAID"}` (enum values
are member names; see "Amendment (M46)").

### 4. Scope and permissions

- A widget is listed for an admin only if the admin may view its model
  (permission and `has_view_permission` without an object), exactly like
  the model list in `/meta`.
- Its data is computed with the model's `visible_rows` criterion, so two
  admins with different scopes see different numbers. Like list totals,
  widget numbers do not apply the per-object `has_view_permission(obj)`
  (documented).
- Foreign-key labels in a chart or a recent-records widget follow list
  label rules (A1, ADR-0014): the key when the target is not viewable or
  the row is hidden.

### 5. Contract (additive)

- `MetaResponse.dashboard: list[WidgetMeta] = []`, the widgets this admin
  may see, in declaration order. `WidgetMeta` has `id` (the widget's
  position, as a string), `kind` (`"metric"`, `"records"`, `"chart"`),
  `title` and `identity`, plus:
  - records: `fields` (the columns to render);
  - chart: `chart_kind`, `bucket`, `aggregate` and `group_label` (the
    group field's label) and `value_label` (the aggregated field's label,
    or "Count").
- `GET {base_url}/api/v1/dashboard/{id}` returns `WidgetData`, a tagged
  union on `kind`:
  - `{"kind": "metric", "value": int | float | str | null}`
  - `{"kind": "records", "rows": Row[]}` (the list's `Row` shape)
  - `{"kind": "chart", "points": [{"key": wire value | null, "label": str,
    "value": int | float | str | null, "other": bool}], "truncated": bool}`
  A widget the admin may not see, or an unknown id, is `404`.
- **Numbers.**

  | Aggregate | Result |
  |---|---|
  | `count` | int |
  | `sum`/`min`/`max` of an integer field | int; a decimal string above 2**53 − 1 (the existing safe-integer rule) |
  | `sum`/`avg`/`min`/`max` of a `Numeric` field | decimal string at the column's scale (`avg` rounded half-even, `Decimal.quantize`'s default) |
  | `sum`/`avg`/`min`/`max` of a `Float` field | float |
  | `avg` of an integer field | float |
  | `min`/`max` of a date or datetime field | its wire string |
  | `sum` of no rows | 0 (`0.0` for `Float`; `"0.00"` at the column's scale for `Numeric`) |
  | `avg`/`min`/`max` of no rows | null |

  Results are normalized in Python, so the dialects' different return
  types (`AVG(int)` is a decimal on PostgreSQL and MySQL, a float on
  SQLite) give the same JSON. Tested on all three databases.

### 6. Charts: buckets and groups

- **Date buckets are UTC.** Weeks start on Monday (ISO). Labels and keys
  are ISO bucket starts: `YYYY-MM-DD` for days and weeks, `YYYY-MM` for
  months, normalized in Python from whatever the dialect returns; never
  locale strings (the SPA formats them).
- The window is the last `limit` calendar buckets ending with the current
  UTC bucket, so the query is bounded by `window_start <= col <
  end_of_current_bucket`. Rows dated after the end of the current bucket
  are not counted; rows dated later within the current bucket (later
  today, this week, this month) are counted in it (amended in M46).
  Buckets without rows are filled with 0 (count, sum) or null on the
  server.
- Naive `DateTime` columns are taken as UTC (documented); `Date` columns as
  dates.
- Per-dialect expressions, pinned and tested:
  - PostgreSQL: `date_trunc('day' | 'week' | 'month', col AT TIME ZONE
    'UTC')` for `timestamptz`, `date_trunc(..., col)` for naive timestamps,
    and `date_trunc(..., col::timestamp)` for `Date` columns (a bare `date`
    would be truncated in the session time zone); tested with a non-UTC
    session `TimeZone`;
  - MySQL: `DATE(CONVERT_TZ(col, @@session.time_zone, '+00:00'))` for
    `TIMESTAMP` columns, `DATE(col)` otherwise; weeks
    `DATE_SUB(d, INTERVAL WEEKDAY(d) DAY)`; months `DATE_FORMAT(d,
    '%Y-%m-01')`. `CONVERT_TZ` returns NULL for a named session time zone
    when the server's time zone tables are not loaded: a NULL bucket from a
    non-NULL column is an error (`500`, logged), never an empty chart. The
    docs say `TIMESTAMP` buckets need an offset-style session `time_zone`
    or the tables loaded; tested with a named zone;
  - SQLite: `date(col)`; weeks `date(col, '-6 days', 'weekday 1')`; months
    `strftime('%Y-%m-01', col)`.
- **Category groups** (enum, boolean, foreign key) are kept top-N by value,
  descending, ties broken by `key`, with `limit` points; the null group
  competes like any other. The "Other" point is extra (not counted in
  `limit`).
  - For `count` and `sum`, the rest is summed into one point with
    `other: true` and the label "Other".
  - For `avg`, `min` and `max`, the rest is dropped and `truncated` is
    true.
  - The null group is a point with `key: null` and the label "(none)".
  - `key` carries the wire value, so a real value labelled "Other" never
    collides with the remainder point.

### 7. Queries

- Built in `query/` only: `select(aggregate).where(scope, where, window)`,
  with `GROUP BY` for charts. The structural visibility test covers the
  new builders.
- Each widget is one request, so a slow widget does not hold the others;
  the SPA loads them in parallel. Results are not cached in v0.5.

### 8. UI

- Widgets render above the model grid on the dashboard, in declaration
  order, in a responsive grid. With no widgets the dashboard is unchanged.
- Charts are FastStudio's own SVG components: bars, or a polyline for
  dates, with axis labels from `WidgetMeta`, using presentation attributes
  and CSS classes only (no inline `style`, so the CSP is unchanged). Each
  chart has a text title, `role="img"` with a summary, and a "Show as
  table" toggle with the same data.
- Loading, empty and error states per widget; an error in one widget does
  not hide the others.

## Amendment (M46, 2026-12-13)

Clarifications from the M46 implementation and reviews (architect, code
and security), approved by the maintainer. They describe the shipped
behaviour; nothing above is reversed.

- **§1 Widgets.** Widgets are immutable dataclasses; their constructor
  arguments are readable attributes after normalization (`title`
  stripped, `where` a read-only mapping, `ordering` and `fields` tuples).
  Equality and hashing are by identity.
- **§3 `where`.** Enum values are the list filter's wire values, i.e.
  member names (`OrderStatus.paid` is `"paid"`), not `.value`; booleans
  are `True`/`False` or `"true"`/`"false"`, and `None` (or `"null"`)
  selects NULL on a nullable field.
- **§5 Numbers.** `avg` is computed as `SUM`/`COUNT` of the non-null
  values and divided in Python (exact for integer and `Numeric` fields,
  since MySQL rounds `AVG` of integers to four decimals). An `avg` of a
  `Numeric` column without a scale is a decimal string rounded to 28
  significant digits, half-even.
- **§6 Window.** Rows dated after the end of the current bucket are not
  counted; rows dated later within the current bucket are counted in it
  (this replaces "rows dated in the future are not counted", which
  contradicted the window bound).
- **§6 Category groups.** The remainder point has `key: null` and
  `other: true`, so it shares `key: null` with the null group; clients
  identify a point by `(other, key)`. For foreign-key groups the
  top-`limit` cut is made in SQL (by the database's aggregate, ties by key
  in the database's collation); enum and boolean groups are ranked in
  Python, ties by wire key. The remainder is read by a second query, so a
  chart is not a single snapshot under concurrent writes.

## Alternatives considered

- **Host data functions.** More flexible, but a host function would own
  scoping, and its output shape would need its own validation and escaping.
  A later ADR can add it on top of the same `WidgetData` schema.
- **A chart library.** A new frontend dependency and bundle size, and some
  libraries set inline styles that the CSP blocks.
- **One `/dashboard` request for all widgets.** One slow aggregate would
  delay every widget.
- **Validating in `Admin.__init__`.** Models are registered after it runs.
- **A time window on metrics ("orders today").** Additive later as an
  optional keyword (`period=...`), computed from the server clock; left out
  of v0.5 to keep the first version small.

## Consequences

- No behaviour change on upgrade: the dashboard is unchanged without
  `dashboard`.
- New public names: `faststudio.dashboard` (`Metric`, `RecentRecords`,
  `Chart`) and `Admin(dashboard=...)`.
- Threat model: T4 (query building) and T9 (authorization) gain the widget
  rows; aggregates are a read path like lists.
- Tests: validation of every widget option in both places; the unregistered
  model case; scope and permission matrix rows (hidden model, scoped
  admin); the number table, date buckets, windows, zero-filling, top-N,
  "Other" and truncation on SQLite, PostgreSQL and MySQL; the SVG
  components' accessibility (vitest) and a Playwright dashboard check in
  `examples/basic`.
