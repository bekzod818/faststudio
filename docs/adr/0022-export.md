# ADR-0022: Export to CSV and Excel

- Status: Accepted (2026-12-06, maintainer approval of PR #50, after the
  M33 architect review)
- Date: 2026-12-06
- Builds on: ADR-0008, ADR-0011, ADR-0014, ADR-0016, ADR-0019, ADR-0020.
  Plan: docs/plans/v0.4.md

## Context

Admins want to take a filtered list out of FastStudio as a spreadsheet.
Today the only way out is page by page through the list API, which is capped
by `max_page_size` (≤ 1000) and `max_list_offset`. Those caps exist to stop
unbounded scans, and bulk reading is the main exfiltration path for a
compromised or over-privileged admin account.

The maintainer decided (2026-12-06):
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
     through the existing `extra_permissions` path. It goes through the
     same codename validation, including the length check.
     `syncpermissions` creates it, and backends grant it like any other
     codename. If the host already declares `extra_permissions["export"]`,
     its label is kept.
   - As with every extra permission, `"export"` can also be named as an
     action's `permission` (ADR-0015). This is documented.
   - An export needs all of these:
     - the view permission;
     - the model's `has_view_permission` hook, without an object;
     - `<identity>.export`.
   - Superusers pass as usual (`AllPermissions`).

3. **Contract (additive).**
   - `ModelMeta.export_formats: list[Literal["csv", "xlsx"]]` lists the
     formats this admin may use now. It is empty when export is off or not
     permitted.
   - `MetaResponse.max_export_rows: int` sits next to `max_action_keys`.
     The SPA compares it with the list's `total` before starting a
     download, and shows the cap.
   - New ErrorCode `export_too_large`. Its message states the cap;
     `details` stays a list of validation issues, as the contract defines.
   - `ModelMeta.permissions` does **not** gain a key. The compat snapshots
     pin its exact shape, and `export_formats` already tells the UI
     everything.

4. **Route.**
   - `GET /api/v1/models/{identity}/export?format=csv|xlsx` takes the list
     parameters `q`, `ordering` and filters. Paging parameters give `400`.
   - It sits in the protected router and the route-enumeration
     authorization test.
   - As a GET it is not subject to CSRF. The same-origin guard (ADR-0008)
     refuses cross-site requests that browsers mark as such. A cross-site
     top-level navigation from an old browser without `Sec-Fetch-Site`
     would pass, but it only saves the victim's own data into the victim's
     own browser.
   - The SPA starts the download by navigation (`<a href download>`), so
     there is no `blob:` URL and the CSP is unchanged. Before navigating it
     checks `export_formats` and `max_export_rows` against the current
     `total`, so the expected refusals show as messages, not as a
     downloaded JSON file.

5. **Order of checks.** All of these happen before the response starts, and
   any refusal is an ordinary JSON error:
   1. Authentication and the permission checks of §2 (`403`).
   2. Parameter parsing (`400`) and the format check (`422` for `xlsx`
      without the extra).
   3. The per-admin concurrency slot (§7). If it is taken, the answer is
      `429 rate_limited`.
   4. The count of matching rows. Over the cap, the answer is
      `422 export_too_large`.
   5. The audit event (§11).

6. **Data.**
   - Rows are scoped by `Scope.where` (`visible_rows`). The list pipeline's
     search, filters and ordering apply, with the key columns as the final
     sort keys.
   - Values use their wire form (`encode_field`, so field adapters apply).
   - FK columns export the key, plus the target's label in a
     `<field> (label)` column. Labels are resolved in batches through
     `relation_labels`, so a target model the admin may not view is never
     queried; its label shows the raw key, as in lists (ADR-0011
     amendment A1).
   - Label queries run on a **second session**, not on the session that
     holds the open cursor. MySQL server-side cursors (aiomysql/asyncmy
     `SSCursor`) are unbuffered, and any other query on that connection
     before the result is fully read fails with "Commands out of sync".
     The label session is scoped the same way through `relation_labels`.
     It does not share the read snapshot, which is acceptable for labels.
     CI runs an FK export on MySQL.
   - **Reading.** One `SELECT`, read through a server-side cursor with
     `session.stream(...)` and `yield_per(500)` inside one read
     transaction. There is no keyset paging, so nullable or mixed-direction
     ordering needs no special predicate.
   - The stream stops after `max_export_rows` rows whatever the earlier
     count said, because under READ COMMITTED the count and the rows can
     see different snapshots.
   - The request's database session stays open while the body streams.
     This relies on FastAPI running yield-dependency teardown after the
     response, which the pinned `fastapi>=0.120.1` does. A test pins it.
   - CSV is sent with `StreamingResponse`. It is FastStudio's first
     streaming route, so a test proves that the security headers, session
     refresh and same-origin guard still apply to it.

7. **Limits.**
   - `Admin(max_export_rows=10_000)` is validated between 1 and 1,000,000.
   - **One export at a time per admin account per process.** The limit is
     per process, so with N workers an admin can run N exports at once;
     this is documented.
   - The slot is taken in step 3 of §5. Ownership then passes in two
     stages:
     - **In the route.** Until the response object exists, the route owns
       the slot. Any exception after step 3 releases it before
       propagating: the `422 export_too_large` refusal, a failed audit
       setup, or a crash.
     - **In the response.** Once the response (a small response subclass)
       is built and returned, it owns the slot. It releases it in a
       `try/finally` around its ASGI `__call__`, not inside the body
       generator, so it is released however streaming ends: a client that
       disconnects before or during the stream, or a failed send.
     - The clean-up after an interrupted export (closing the rows' cursor
       and the body generator) is shielded from cancellation and waits at
       most 10 seconds.
   - Tests: a `422 export_too_large` followed by a second export does not
     get `429`, and neither does a disconnect followed by a second
     export.

8. **CSV.**
   - Uses the stdlib `csv` module, UTF-8 with a BOM, and a header row from
     the column labels.
   - **Formula injection.** A text value whose first character is `=`,
     `+`, `-`, `@`, a tab or a carriage return is prefixed with `'`. This
     applies to every value that is text on the wire, whatever its field
     type, plus FK labels and header cells. (Amended in M38: the first
     draft exempted decimal, date, time and UUID fields by type, but an
     adapter (ADR-0019) may publish any string under those types.)

     Values that are numbers or booleans on the wire (integer, float, JSON
     numbers) are not escaped, and neither is a decimal whose wire text is
     a plain negative number, so `-5` and `-1.50` stay as they are. Native
     date, time and UUID values never start with an escaped character.
     Leading spaces and full-width variants (`＝`) are not escaped: the
     common spreadsheets do not run them as formulas.

9. **Excel.**
   - `pip install "faststudio[excel]"` adds `openpyxl` (MIT), used in
     write-only mode. Only the export module imports it, lazily, and a test
     asserts that nothing else does.
   - Without the extra, `xlsx` is not listed in `export_formats`, and the
     route answers `422` for it.
   - Every cell is written with its data type forced to string, so a value
     starting with `=` is never a formula. No literal `'` is added.
   - Characters openpyxl refuses (`ILLEGAL_CHARACTERS_RE`) are removed, and
     cells are cut to Excel's limit of 32,767 characters.
   - An xlsx file is a zip that is only complete when saved, so it cannot
     stream. The workbook is written to a spooled temporary file within the
     row cap, then sent. An error while building it is still an ordinary
     `500` before any byte is sent.

10. **Response.**
    - `Content-Type`: `text/csv; charset=utf-8`, or the xlsx type.
    - `Content-Disposition: attachment` with filename
      `<identity>-<UTC date>.<ext>`. Identities are already limited to
      `[a-z0-9_-]`.
    - `Cache-Control: no-store`, like every API response.

11. **Audit.**
    - Each export records an event with action `export` and no key. It is
      written in step 5 of §5, after the count and before the first byte.
      A client that drops the connection mid-stream therefore still leaves
      a record.
    - Its changes hold the format, the expected row count, the **names** of
      the filters used and whether a search was used, never their values.
    - Recording fails open with an error log, like auth events (ADR-0016
      §5), because an export changes no data.
    - The `AuditEvent.action` docstring lists `export`.
    - Export events have no key. For a model whose `visible_rows` scopes
      some admins, those admins do not see its export events
      (`visible_events` needs a key in scope); unscoped viewers and
      superusers do. This is documented.

12. **Threat model.** A new T11 covers:
    - bulk exfiltration (mitigated by the opt-in, the permission, the
      scope, the cap and the audit event written before streaming);
    - formula injection;
    - cost (mitigated by the cap and the per-admin concurrency limit).

## Consequences

- Hosts turn export on per model and grant it per group. Nothing is
  exported in an app that does not opt in.
- Large tables need either a higher `max_export_rows` or narrower filters.
  The cap is published in `/meta` and shown in the UI.
- The streaming route is new ground. The middleware stack, the
  dependency-teardown order and the release of the concurrency slot are
  tested on it.

## Alternatives considered

- **View permission is enough.** Simpler, but it gives every viewer a bulk
  exfiltration path. Rejected by the maintainer.
- **Keyset paging over the list ordering.** Rejected: nullable columns sort
  differently on each dialect, and mixed ASC/DESC defeats row-value
  comparison. One cursor-streamed query is simpler and correct.
- **Background export jobs with download links.** These need storage and a
  job queue, which belong to the v0.5 uploads and storage work.
- **Adding `export` to `ModelMeta.permissions`.** Rejected because it would
  change a response shape that the compat snapshots pin.
