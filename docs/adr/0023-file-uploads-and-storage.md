# ADR-0023: File and image uploads with pluggable storage

- Status: Accepted (2026-12-11, maintainer approval of PR #65, after the
  M42 architect review, docs/plans/v0.5.md §8)
- Date: 2026-12-11
- Builds on: ADR-0004, ADR-0006, ADR-0008, ADR-0011, ADR-0014, ADR-0016,
  ADR-0019, ADR-0020, ADR-0022. Plan: docs/plans/v0.5.md

## Context

Admins need to attach files to records: a product photo, a contract PDF, a
scanned invoice. FastStudio writes records as JSON (`extra="forbid"`,
ADR-0011), has no multipart parser (`python-multipart` is not a dependency)
and serves everything under one strict CSP (`img-src 'self' data:`,
ADR-0006). Uploads add risks no other feature has: content the server
stores and later hands back to a browser (stored XSS, content sniffing),
unbounded request bodies, slow transfers that hold resources, and files
that outlive their records.

The maintainer decided (2026-12-11):
- storage is pluggable: a public `Storage` protocol, with a built-in local
  filesystem storage and no new dependency; S3 and others can come later as
  contrib or an extra;
- files are served back only through an authenticated admin route, never
  from storage URLs;
- images are shown inline only for an allowlist of raster types; SVG is
  always a download.

## Decision

### 1. Declaration

- New option `ModelAdmin.uploads: Mapping[str, Upload]`, default `{}`.
- `Upload(*, kind="file", max_bytes=10 * 2**20, accept=None)` lives in the
  new public module `faststudio.storage`. All arguments are keyword-only.
  - `kind` is `"file"` or `"image"`.
  - `max_bytes` is validated between 1 and 1 GiB.
  - `accept` is a tuple of media types from FastStudio's fixed type table
    (§3), or `None` for any type in the table plus unknown files (served as
    `application/octet-stream`). Script-capable types (`text/html`,
    `image/svg+xml`, `application/xhtml+xml`, `text/xml`,
    `application/xml`, `text/javascript`, `application/javascript`) are
    refused at registration. For `kind="image"`, `accept` must be `None` or
    a subset of PNG, JPEG, GIF and WebP.
- `Admin(storage=...)` sets the storage for every upload field of that
  admin. There is no per-field storage in v0.5 (adding it later is
  additive). A model that declares `uploads` while the admin has no storage
  is refused at registration.
- Each name must be a mapped `String`/`Text` column of this model that is
  not a key, not a foreign key, not excluded, has no field adapter
  (ADR-0019) and is not in `ModelAdmin.widgets`. A `String(n)` needs
  `n >= 133` (the longest key, §2). It may be in `readonly_fields`: then
  it is shown and downloadable, never written through the admin.
- Upload fields cannot be in `search_fields`, `list_filter` or ordering.
  They can be in `list_display` (the name, linked to the download) and in
  `export_fields` (the name).
- Models of an `AccountGuard` or a `PermissionSchema` cannot declare
  uploads in v0.5.
- Anything else is a `ConfigurationError` at registration.

### 2. What the column stores

An opaque key that FastStudio generates: `<32 lowercase hex>/<safe name>`.
- The safe name is ASCII: from the original name (NFKC first), every
  character outside `[A-Za-z0-9._-]` becomes `_`; leading characters that
  are not alphanumeric are dropped; the extension (after the last `.`) is
  kept only if it has 1 to 10 characters; the name is cut to 100
  characters keeping that extension; an empty result becomes `file` plus
  the extension. So a key is
  at most 133 characters, fits any filesystem's 255-byte name limit, never
  depends on Unicode normalization (HFS+ NFD), never starts with a formula
  trigger, and fits a latin1 MySQL column.
- Every key read from the database is matched against
  `^[0-9a-f]{32}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$` before it reaches a
  storage. A value that does not match (hand-written) is treated as no
  file: the field reads as null (§4), downloads answer `404`, and
  FastStudio never deletes it.

### 3. Types

FastStudio keeps a fixed internal table of extensions and media types
(never the stdlib `mimetypes`, which reads host files and varies by
machine).
- At upload, `accept` is checked by the file's extension, plus a check of
  the leading bytes for the signatures FastStudio knows: PDF, ZIP-based
  formats (DOCX, XLSX, ODT, ZIP) and the four raster images. A known
  extension whose leading bytes do not match is refused (`422`).
- `kind="image"` decides only by the leading bytes (at least 12 are
  buffered; WebP needs them), never by the name or the declared type.
- At download, the type comes from the same table by the stored name's
  extension; unknown extensions are `application/octet-stream`. The table
  holds no script-capable type, so `.html`, `.svg`, `.xml` or `.js` files
  (accepted when `accept=None`) are always sent as
  `application/octet-stream` attachments.

### 4. Contract (additive)

- New field types `file` and `image`.
- `FieldMeta.upload: UploadMeta | None = None` (like `widget`), with
  `max_bytes` and `accept`. The kind is the field type. `max_length` is
  null for upload fields.
- **Read:** a file field's value is `{"name": "<safe name>"}` or null. A
  stored value that is not a valid key reads as null. The key never leaves
  the server.
- **Write** (create and PATCH):
  - field omitted: unchanged (the SPA never echoes the read object);
  - `null`: clears the field;
  - an upload token (a string): sets or replaces the file.
  - Anything else is `422`. The token's annotation does not inherit the
    column's length.
- `UploadResponse { token: str, name: str }`.
- The existing error code `413 payload_too_large` is reused.

### 5. Upload route

`POST {base_url}/api/v1/models/{identity}/fields/{field}/upload`, next to
the existing `/fields/{field}/choices`. `POST` because each call creates a
new key. The body is the raw file; `X-FastStudio-Filename` carries the
original name, percent-encoded UTF-8.
- Behind the same-origin guard and CSRF, like every write.
- Needs `create` or `edit` permission on the model (with its hooks, without
  an object). `field` must be an upload field the admin may write (not
  read-only).
- Order: permission and field checks; then the database session is
  released; then the body is read. No pooled connection is held while
  bytes move.
- The JSON `MAX_BODY_BYTES` (1 MiB) does not apply. `max_bytes` is checked
  on `Content-Length` before reading, and again while streaming; over it is
  `413`.
- The type check (§3) runs on the first bytes, before anything is written.
- The file is saved under a new key. If saving fails or the cap fires
  mid-stream, FastStudio calls `delete(key)` and answers the error; nothing
  is kept.
- The answer is a **signed upload token** (itsdangerous, the admin secret,
  a salt that includes the admin's `base_url`) binding the admin account's
  id, `identity`, `field`, the key and the name, valid for one hour.
- One upload at a time per admin account per process (`429`), as for
  export (ADR-0022). The UI uploads several fields one after the other.

### 6. Saving a record

- Create and update verify the token: signature, expiry, admin, model and
  field must match, and the key must have the right shape. Any failure is
  `422` on that field, with no detail about which check failed.
- **One key, one row.** If the token's key equals the record's current
  value (a retried PATCH), the field is unchanged. Otherwise, inside the
  write's transaction, the server refuses (`422`) a token whose key is
  already stored in that column by any row (an unscoped internal read,
  §7). So a token cannot attach one file to two rows.
- The key is stored inside the write's transaction, with every existing
  check (permissions, `visible_rows`, escalation, account guard, audit).
- A token replayed within its hour after its file was cleared and deleted
  stores a key whose file is gone: downloads answer `404` and the UI shows
  "file missing". This is accepted (the same admin, model and field).

### 7. File lifecycle

- After a write commits, the file the field held before (replaced or
  cleared) is deleted from storage, unless the key is still referenced.
  The reference check is `exists(column == old_key)` on the column's table
  (per table and column, not per model, so inheritance and two models
  mapping one table are covered), run after the commit, without scope: an
  **unscoped internal read** (ADR-0014 point 7), listed in
  `UNSCOPED_BUILDERS`. A scoped admin's change therefore never deletes a
  file that a row they cannot see still uses.
- Record deletes through the admin (the delete route and `delete_selected`)
  delete the record's files after the commit, with the same check.
- Custom actions, Core statements, other code and database cascades leave
  files behind; `pruneuploads` collects them.
- Invalid (hand-written) keys are never deleted.
- Deletion failures are logged, never raised.

### 8. `pruneuploads`

`faststudio pruneuploads --app ... --older-than DAYS [--dry-run] [--yes]`.
- Lists the storage's keys (`Storage.keys()`), and deletes those older than
  the given age that no upload column of any registered model references.
- `--older-than` is in days, like `pruneaudit`, and at least 1, which is
  longer than a token's life, so an upload waiting to be saved is never
  removed.
- Asks before deleting unless `--yes`; `--dry-run` only reports.
- Refused for a storage without `keys()`.
- A storage root must belong to exactly one `Admin`; otherwise one admin's
  prune deletes the other's files (documented).

### 9. Download route

`GET {base_url}/api/v1/models/{identity}/items/{pk}/files/{field}`.
- The record is loaded like a retrieve (view permission and hook,
  `visible_rows`; missing or hidden is `404`), and the field must be
  visible to the admin. The key is validated (§2). The storage's `open` is
  awaited, so a missing file is `404` before any byte is sent.
- Then the database session is released, and the bytes are streamed.
- Headers: `Content-Disposition: attachment; filename*=UTF-8''<safe
  name>`, `X-Content-Type-Options: nosniff`, `Cache-Control: private,
  no-store`, and the download CSP below.
- `inline` is parsed strictly: absent, or `1`; anything else is `422`.
  `inline=1` is honoured only for upload fields of `kind="image"` whose
  leading bytes are one of the four raster types; the type is then the
  sniffed one and the disposition `inline`. Everything else, SVG included,
  is an attachment with the type from §3.
- Downloads are not audited, like record views.
- **Per-response CSP.** `SecurityHeadersMiddleware` owns a second constant,
  `DOWNLOAD_CSP = "sandbox; default-src 'none'; frame-ancestors 'none';
  base-uri 'none'; form-action 'none'"`, and applies it (and `private,
  no-store`) when the route marks the ASGI scope. It never trusts a CSP
  header from a response, so no route can weaken the policy. Tests show the
  override survives the middleware and that no other route gets it.

### 10. `Storage` protocol

Public, in `faststudio.storage`:

```python
class Storage(Protocol):
    async def save(self, key: str, chunks: AsyncIterator[bytes]) -> None: ...
    async def open(self, key: str) -> AsyncIterator[bytes]: ...
    async def delete(self, key: str) -> None: ...
```

- `save` consumes `chunks`; if `chunks` raises, nothing may remain at
  `key` (FastStudio also calls `delete`).
- `open` is a coroutine: awaiting it raises `FileNotFoundError` for a
  missing key, before any byte; it returns an async iterator of chunks.
- `delete` of a missing key is not an error.
- Optional member: `def keys(self) -> AsyncIterator[tuple[str, datetime]]`
  (key and modification time, timezone-aware UTC), used by `pruneuploads`.
- `StorageUnavailable` signals an unreachable backend: the routes answer
  `503 service_unavailable`.
- Like `AuditSink` and `SessionStore`, the protocol grows only through
  optional members that FastStudio looks for.

### 11. `LocalStorage(root)`

Built in, no dependency.
- The root must exist and be a directory at startup. It must not be under
  any directory a web server serves (documented).
- A key maps to `root/<hex>/<name>`. Files are opened with `O_NOFOLLOW`
  and directory-relative calls (`dir_fd`) where the platform supports them,
  so a symlink planted in the root cannot redirect a read or write; on
  platforms without them (Windows) the resolved path is checked to stay
  under the root before each call (documented).
- Writes go to a temporary file in the same directory, renamed into place;
  directories are `0700`, files `0600`. `keys()` skips temporary files.
  Blocking calls run in a worker thread.
- For single-host deployments; several hosts need shared storage or a host
  `Storage`. The deployment notes cover proxy body-size and timeout limits.

### 12. Other features

- **Audit (ADR-0016).** Changes of a file field are diffed by key and
  recorded as `{"name": ...}`, so replacing `photo.png` with another
  `photo.png` is recorded. `audit_redact` wins. The key and the token are
  never recorded.
- **Export (ADR-0022).** A file field exports its name.
- **Composite keys (ADR-0020).** The download route takes the wire key.

### 13. UI

- A file input per upload field on create and edit, with the limits from
  `UploadMeta`, a progress bar, and "Remove" to clear. The upload starts
  when a file is chosen; several fields upload one after the other (the
  per-admin slot), and a `429` is retried after the running upload ends.
  The form sends the token.
- Images show a preview through `inline=1` (same origin, so the existing
  `img-src 'self'` allows it). Read-only upload fields show the name and a
  download link only. No new frontend dependency.

## Amendment (M43)

Clarifications from the M43 reviews; the design is unchanged.

- **One key, one row is best effort.** The check reads without a lock and
  FastStudio adds no unique constraint to host tables, so two concurrent
  writes with the same token (the same admin, within its hour) can both
  store the key. Therefore the delete path (§7) never assumes one row per
  key: it always runs the unscoped `exists` reference check after the
  commit. Hosts may add a unique index on upload columns.
- **Keys are not secrets.** A token is signed, not encrypted, so its
  holder can read the key in it. No route accepts a key from a client:
  writes take only signed tokens, and downloads are addressed by record
  and field.
- **Safe names on every platform.** Trailing dots are dropped and Windows
  device names (`CON`, `NUL.txt`, `COM1.png`, ...) get a `file_` prefix.
- **Nothing remains after a failed upload,** also when the rename into
  place fails or the request is cancelled (FastStudio still calls
  `delete`). `LocalStorage` opens files non-blocking, so a planted FIFO
  cannot hold a worker thread.
- **Size cap first.** When the body passes `max_bytes`, the answer is `413`
  even if a storage wraps the error.
- `faststudio.storage` exports exactly its four names; `LocalStorage` has
  no public `root`.

## Alternatives considered

- **Multipart form writes.** Needs `python-multipart` as a required
  dependency and a second body format on every write route.
- **Storage URLs (signed links to S3 and the like).** Access control would
  move to the storage backend, `visible_rows` could not apply at download
  time, and the CSP would have to allow another origin. A later ADR can add
  them as an optional storage member.
- **Per-field storages.** More cases for the reference check and
  `pruneuploads`; additive later.
- **Thumbnails.** Need Pillow (an extra) and decoding untrusted images on
  the server. The UI scales the original.
- **Inline SVG.** SVG is a script-capable document; it is never inline.
- **Unicode file names in keys.** Byte-length limits, filesystem
  normalization and MySQL character sets make them unsafe for keys; the
  original name is not kept.

## Consequences

- No behaviour change on upgrade: nothing changes until a model declares
  `uploads` and the admin sets a storage.
- New public names: `faststudio.storage` (`Storage`, `LocalStorage`,
  `Upload`, `StorageUnavailable`), `ModelAdmin.uploads`,
  `Admin(storage=...)`, the `pruneuploads` command.
- New threat-model section T12 (stored content, body size and transfer
  time, key handling, lifecycle).
- Tests: type checks (polyglots, truncated headers, SVG renamed `.png`, a
  PDF extension with other bytes), the size cap with and without
  `Content-Length`, the session released during transfers, traversal and
  symlink planting in `LocalStorage`, token tampering and replay across
  admins, mounts, models and fields, one key per row, download scope and
  headers including the CSP override, delete-after-commit with the unscoped
  reference check, `pruneuploads` with referenced, unreferenced and recent
  keys, on SQLite, PostgreSQL and MySQL.
