# ADR-0024: Dashboard widgets

- Status: Proposed (M42, for maintainer approval)
- Date: 2026-12-11
- Builds on: ADR-0003, ADR-0006, ADR-0011, ADR-0014. Plan: docs/plans/v0.5.md

## Context

The dashboard (`/`) lists the registered models and nothing else. Admins
ask for the numbers they check every day: how many orders today, the latest
sign-ups, revenue per month. Hosts must not need to write frontend code
(ADR-0003), the SPA runs no host JavaScript under its strict CSP (ADR-0006),
and every row FastStudio reads goes through the scoped query builders
(ADR-0014).

The maintainer decided (2026-12-11):
- built-in widget kinds, declared in Python, with data computed by
  FastStudio through the scoped query builder (no host data functions);
- charts are drawn by FastStudio's own small SVG components, with no chart
  library.

## Decision

1. **Declaration.** `Admin(dashboard=[...])`, default `()`, takes widgets
   from the new public module `faststudio.dashboard`:
   - `Metric(model, title, aggregate="count", field=None, where=None)`: one
     number, the count of rows, or the `sum`, `avg`, `min` or `max` of a
     numeric field.
   - `RecentRecords(model, title, ordering, fields=None, limit=5)`: the
     first `limit` rows (1 to 20) in `ordering`, each linking to its record.
   - `Chart(model, title, group_by, bucket=None, aggregate="count",
     field=None, where=None, kind="bar", limit=12)`: one series. `group_by`
     is an enum, boolean or foreign-key field (one bar per value, labels
     resolved like list labels), or a date or datetime field with `bucket`
     `"day"`, `"week"` or `"month"` (UTC buckets; `limit` most recent
     buckets, 1 to 60). `kind` is `"bar"` or `"line"`.
   `model` is a registered model class. Widgets are validated after all
   registrations, at startup: the model is registered, every field exists, is
   not excluded and has the right type, `sum`/`avg` need a numeric field, and
   `ordering` uses the model's sortable fields. A bad widget is a
   `ConfigurationError`.

2. **`where`.** A static filter: a mapping of field name to one value,
   validated like a `list_filter` value (the field must be in the model's
   `list_filter`). It is fixed in code; no request input reaches it. Example:
   `where={"status": "paid"}`.

3. **Scope and permissions.**
   - A widget is listed for an admin only if the admin may view its model
     (permission and `has_view_permission` without an object), exactly like
     the model list in `/meta`.
   - Its data is computed with the model's `visible_rows` criterion, so two
     admins with different scopes see different numbers.
   - Foreign-key labels in a chart or a recent-records widget follow the
     same rules as list labels (A1, ADR-0014): the key when the target is not
     viewable or the row is hidden.

4. **Contract (additive).**
   - `MetaResponse.dashboard: list[WidgetMeta]`, the widgets this admin may
     see, in declaration order. `WidgetMeta` has `id` (its position as a
     string), `kind`, `title`, `identity` and, for charts, `chart_kind`.
   - `GET {base_url}/api/v1/dashboard/{id}` returns `WidgetData`:
     `{"value": number | null}` for a metric, `{"rows": Row[]}` for recent
     records (the list's `Row` shape, `list_display` or `fields` columns),
     or `{"points": [{"label": str, "value": number}]}` for a chart. A
     widget the admin may not see is `404`.
   - Numbers are JSON numbers; `sum`/`avg` of decimal fields are sent as
     strings, like decimal values elsewhere.

5. **Queries.** Built in `query/` only, as `select(aggregate).where(scope,
   where)`, with `GROUP BY` for charts. Date buckets are dialect-specific
   expressions (`date_trunc` on PostgreSQL, `DATE_FORMAT` on MySQL,
   `strftime` on SQLite), each covered by tests on all three databases.
   - Each widget is one request, so a slow widget does not hold the others;
     the SPA loads them in parallel.
   - Chart groups are capped (`limit`, and at most 60 categories for
     non-date groups; the rest are summed into an "Other" point).
   - Results are not cached in v0.5.
   - The existing per-request session and the list's statement rules apply;
     the structural visibility test covers the new builders.

6. **UI.**
   - Widgets render above the model grid on the dashboard, in declaration
     order, in a responsive grid. With no widgets the dashboard is unchanged.
   - Charts are FastStudio's own SVG components: bars or a polyline with
     axis labels, using presentation attributes and CSS classes only (no
     inline `style`, so the CSP is unchanged). Each chart has a text title,
     `role="img"` with a summary, and a "Show as table" toggle with the same
     data.
   - Loading, empty and error states per widget; an error in one widget does
     not hide the others.

## Alternatives considered

- **Host data functions.** More flexible, but a host function would own
  scoping, and its output shape would need its own validation and escaping.
  A later ADR can add it on top of the same `WidgetData` schema.
- **A chart library.** A new frontend dependency and bundle size, and some
  libraries set inline styles that the CSP blocks.
- **One `/dashboard` request for all widgets.** One slow aggregate would
  delay every widget.

## Consequences

- No behaviour change on upgrade: the dashboard is unchanged without
  `dashboard`.
- New public names: `faststudio.dashboard` (`Metric`, `RecentRecords`,
  `Chart`) and `Admin(dashboard=...)`.
- Threat model: T4 (query building) and T9 (authorization) gain the widget
  rows; aggregates are a read path like lists.
- Tests: validation of every widget option; scope and permission matrix
  rows (hidden model, scoped admin); date buckets and group caps on SQLite,
  PostgreSQL and MySQL; the "Other" point; the SVG components' accessibility
  (vitest) and a Playwright dashboard check in `examples/basic`.
