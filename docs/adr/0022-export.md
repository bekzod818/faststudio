# ADR-0022: Export to CSV and Excel

- Status: Proposed (M33, 2026-12-06)
- Date: 2026-12-06
- Builds on: ADR-0008, ADR-0011, ADR-0014, ADR-0016, ADR-0019, ADR-0020.
  Plan: docs/plans/v0.4.md

## Context

Admins want to take a filtered list out of FastStudio as a spreadsheet.
Today the only way out is page by page through the list API, which is capped
by `max_page_size` (≤ 1000) and `max_list_offset`. Those caps exist to stop
unbounded scans. Bulk reading is also the main exfiltration path for a
compromised or over-privileged admin account.

The maintainer chose (2026-12-06):
- export is opt-in per model and needs its own permission;
- CSV uses only the stdlib;
- Excel comes through an extra;
- every export is audited;
- a row cap applies.

## Decision

1. **Opt-in.**
   - `ModelAdmin.can_export = False` is a new option.
   - `ModelAdmin.export_fields` lists the exported columns. It defaults to
     `list_display` and is validated like it: known columns or FKs, never
     excluded fields, and no many-to-many fields in v0.4.

2. **Permission.**
   - `can_export = True` adds the extra permission `<identity>.export`
     through the existing `extra_permissions` path, so `syncpermissions`
     creates it and backends grant it like any other codename.
   - If the host already declares `extra_permissions["export"]`, its label
     is kept.
   - Exporting needs the view permission (and the model's
     `has_view_permission` hook) plus `<identity>.export`. Superusers pass
     as usual (`AllPermissions`).

3. **Contract (additive).**
   - `ModelMeta.export_formats: list[Literal["csv", "xlsx"]]` lists the
     formats this admin may use now. It is empty when export is off or not
     permitted.
   - `ModelMeta.permissions` does **not** gain a key: the compat snapshots
     pin its exact shape, and `export_formats` already tells the UI
     everything.
   - New ErrorCode `export_too_large`.

4. **Route.**
   - `GET /api/v1/models/{identity}/export?format=csv|xlsx`, plus the list
     parameters `q`, `ordering` and filters. Paging parameters give `400`.
   - It sits in the protected router and the route-enumeration
     authorization test. As a GET it is not subject to CSRF; the same-origin
     guard (ADR-0008) refuses cross-site requests.
   - The SPA downloads by navigating (`<a href download>`), so there is no
     `blob:` URL and the CSP is unchanged.

5. **Data.**
   - Rows are scoped by `Scope.where` (`visible_rows`), and the list
     pipeline's search, filters and ordering apply, with the key tuple as
     the final sort key.
   - Values use their wire form (`encode_field`, so field adapters apply).
     FK columns export the target's label next to its key (`<field>` and
     `<field> (label)`), resolved in batches within the target's scope.
   - Rows are read in batches of 500 with keyset paging on the ordering
     plus the key tuple, inside one read transaction, and streamed with
     `StreamingResponse`. This is FastStudio's first streaming route; a test
     proves the security headers, session refresh and same-origin guard
     still apply to it.

6. **Limits.**
   - `Admin(max_export_rows=10_000)`, validated between 1 and 1_000_000.
   - The route counts the matching rows first. Over the cap it answers
     `422 export_too_large` with the cap in the details, and nothing is
     streamed.
   - At most one export runs per admin account per process. A second one
     answers `429` (`rate_limited`) while the first is running.

7. **CSV.**
   - Uses the stdlib `csv` module, UTF-8 with a BOM, and a header row from
     the column labels.
   - Against formula injection, a cell whose text starts with `=`, `+`,
     `-`, `@`, a tab or a carriage return is prefixed with `'`. This
     applies to header cells too.

8. **Excel.**
   - `pip install "faststudio[excel]"` adds `openpyxl` (MIT), used in
     write-only mode. It is imported lazily by the export module only, and
     a test asserts that nothing else imports it.
   - Without the extra, `xlsx` is not listed in `export_formats`, and the
     route answers `422` for it.
   - Cells are written as strings (the wire form), so no formula is ever
     evaluated. The same escaping as CSV applies.

9. **Response.**
   - `Content-Type`: `text/csv; charset=utf-8`, or the xlsx type.
   - `Content-Disposition: attachment` with filename
     `<identity>-<UTC date>.<ext>`. The identity is already restricted to
     safe characters.
   - `Cache-Control: no-store`, like every API response.

10. **Audit.**
    - Each export records an event with action `export` and no key.
    - Its changes hold the format, the row count, and the **names** of the
      filters and whether a search was used, never their values.
    - Recording fails open with an error log, like auth events (ADR-0016
      §5), because an export changes no data.
    - The event is written once the export has finished streaming.

11. **Threat model.** A new T11 covers:
    - bulk exfiltration (mitigated by the opt-in, the permission, the
      scope, the cap and the audit event);
    - formula injection;
    - cost (mitigated by the cap and the per-admin concurrency limit).

## Consequences

- Hosts turn export on per model and grant it per group. Nothing is
  exported in an app that does not opt in.
- Large tables need either a higher `max_export_rows` or narrower filters.
  The cap is shown in the UI.
- The streaming route is new ground. The middleware stack and the
  `no-store` header are tested on it.

## Alternatives considered

- **View permission is enough.** Simpler, but it gives every viewer a bulk
  exfiltration path. Rejected by the maintainer.
- **Background export jobs with download links.** These need storage and a
  job queue, which belong to the v0.5 uploads and storage work.
- **Adding `export` to `ModelMeta.permissions`.** Rejected because it would
  change a response shape that the compat snapshots pin.
