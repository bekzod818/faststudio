# ADR-0023: File and image uploads with pluggable storage

- Status: Proposed (M42, for maintainer approval)
- Date: 2026-12-11
- Builds on: ADR-0004, ADR-0008, ADR-0011, ADR-0014, ADR-0016, ADR-0019,
  ADR-0020, ADR-0022. Plan: docs/plans/v0.5.md

## Context

Admins need to attach files to records: a product photo, a contract PDF, an
avatar. FastStudio writes records as JSON (`extra="forbid"`, ADR-0011), has
no multipart parser (`python-multipart` is not a dependency), and serves
everything under one strict CSP (`img-src 'self' data:`, ADR-0006). Uploads
add three risks that no other feature has: content the server stores and
later hands back to a browser (stored XSS, content sniffing), unbounded
request bodies, and files that outlive their records.

The maintainer decided (2026-12-11):
- storage is pluggable: a public `Storage` protocol, with a built-in local
  filesystem storage and no new dependency; S3 and others can come later as
  contrib or an extra;
- files are served back only through an authenticated admin route, never
  from storage URLs;
- images are shown inline only for an allowlist of raster types; SVG is
  always a download.

## Decision

1. **Declaration.**
   - New option `ModelAdmin.uploads: Mapping[str, Upload]`, default `{}`.
   - `Upload(kind="file" | "image", max_bytes=10 * 2**20, accept=None,
     storage=None)` lives in the new public module `faststudio.storage`.
     `accept` is a tuple of media types (for `kind="file"`); `None` accepts
     any type, served as a download. `kind="image"` accepts only PNG, JPEG,
     GIF and WebP, decided by the file's leading bytes, never by the name or
     the declared type.
   - `max_bytes` is validated between 1 and 1 GiB.
   - Each name must be a mapped string or text column of this model that is
     not a key, not a foreign key, not excluded, not read-only and has no
     field adapter; a `String(n)` column needs `n >= 255`. Anything else is a
     `ConfigurationError` at registration.
   - `Admin(storage=...)` sets the default storage; an `Upload` may name its
     own. An upload field with no storage at all is refused at registration.
     Account, group and permission models cannot declare uploads.

2. **What the column stores.** An opaque key that FastStudio generates:
   `<32 hex chars of randomness>/<safe file name>`. The safe name keeps
   letters, digits, `.`, `-` and `_` from the original name (NFKC, at most
   100 characters, never empty, never starting with `.`). The key never
   contains `..`, `/` beyond the one separator, a backslash or control
   characters; every key read from the database is validated against that
   shape before it reaches a storage (a hand-written value is treated as
   missing).

3. **Contract (additive).**
   - New field types `file` and `image`.
   - `FieldMeta.upload: UploadMeta | null` with `max_bytes`, `accept` and
     `kind`; null for other fields.
   - On read, a file field's wire value is `{"name": "<safe name>"}` or
     null. The key never leaves the server.
   - On write, the value is an upload token (below) or null (to clear the
     field). Anything else is `422`.
   - New error code `413 payload_too_large`.

4. **Upload route.**
   `PUT {base_url}/api/v1/uploads/{identity}/{field}`, with the raw file as
   the body and `X-FastStudio-Filename` (percent-encoded UTF-8) naming it.
   - Behind the same-origin guard and CSRF, like every write.
   - Needs `create` or `edit` permission on the model (with its hooks,
     without an object), and `field` must be an upload field the admin may
     write.
   - The size cap is checked on `Content-Length` before reading, and again
     while streaming; a body over `max_bytes` is `413` and nothing is kept.
   - The type check (§1) runs on the first bytes before anything is stored.
   - The file is written to the storage under a new key. The answer is a
     **signed upload token** (itsdangerous, the admin secret, a separate
     salt) binding the admin's id, `identity`, `field`, the key and the
     safe name, valid for one hour.
   - One upload at a time per admin account per process (`429`), as for
     export (ADR-0022).

5. **Saving a record.** Create and update take the token as the field's
   value. The server checks the signature, the expiry, that the admin, the
   model and the field match, and that the key has the expected shape; any
   failure is `422` on that field, with no detail about which check failed.
   The key is stored inside the write's transaction, with every existing
   check (permissions, `visible_rows`, escalation, account guard, audit).
   A token can be used once per record write; using it twice stores the
   same key twice, which §6 handles by never deleting a key still
   referenced.

6. **File lifecycle.**
   - After a write commits, the file the field held before (replaced or
     cleared) is deleted from storage, unless another row of the same field
     still references its key. A record delete through the admin deletes its
     files after the commit. Deletion failures are logged, never raised.
   - Files uploaded but never saved (an abandoned form) stay in storage.
     `faststudio pruneuploads --app ... --older-than HOURS` lists the
     storage's keys (the optional `Storage.keys()` member) and deletes those
     older than the given age that no upload field of any registered model
     references. It asks before deleting unless `--yes`, and is refused for
     a storage without `keys()`.
   - Rows deleted outside the admin leave their files; `pruneuploads`
     cleans them up the same way.

7. **Download route.**
   `GET {base_url}/api/v1/models/{identity}/items/{pk}/files/{field}`.
   - The record is loaded like a retrieve (view permission and hook,
     `visible_rows`; missing or hidden is `404`), and the field must be
     visible to the admin (not excluded).
   - The stored key is validated (§2) and streamed from the storage.
   - Headers: `Content-Disposition: attachment; filename*=UTF-8''<safe
     name>`, `X-Content-Type-Options: nosniff`, `Cache-Control: private,
     no-store`, and a CSP of `sandbox; default-src 'none'` for this response.
   - `?inline=1` is honoured only for `kind="image"` whose first bytes are
     still one of the four raster types; the type is then the sniffed one and
     the disposition `inline`. Everything else, SVG included, is a download
     as `application/octet-stream` unless its type is in the field's
     `accept`.
   - Downloads are not audited, like record views.

8. **`Storage` protocol** (public, `faststudio.storage`):
   - `async save(key: str, chunks: AsyncIterator[bytes]) -> None`
   - `async open(key: str) -> AsyncIterator[bytes]` (raises
     `FileNotFoundError` for a missing key, which the route turns into `404`)
   - `async delete(key: str) -> None` (missing is not an error)
   - optional `async keys() -> AsyncIterator[tuple[str, datetime]]` (key and
     modification time) for `pruneuploads`.
   - `StorageUnavailable` signals an unreachable backend: the routes answer
     `503 service_unavailable`.
   Like `AuditSink` and `SessionStore`, the protocol grows only through
   optional members that FastStudio looks for.

9. **`LocalStorage(root)`.** Built in, no dependency.
   - The root must exist and be a directory at startup.
   - Each key maps to `root/<hex>/<name>`; the resolved path is checked to
     stay under the root (no symlink escape) before every operation.
   - Files are written to a temporary file in the same directory and renamed
     into place; directories are created `0700`, files `0600`. Blocking file
     calls run in a worker thread.
   - It is for single-host deployments; several hosts need shared storage
     (a network volume or a host `Storage`).

10. **Other features.**
    - Export (ADR-0022) writes a file field as its safe name.
    - The audit log records a file field's change as the safe name, never
      the key or the token.
    - Upload fields cannot be in `search_fields`, `list_filter` or
      ordering. They can be in `list_display` (the name, linked to the
      download) and in `export_fields` (the name, as above).
    - Composite keys (ADR-0020) work unchanged: the route takes the wire key.

11. **UI.** A file input per upload field on create and edit, with the
    limits from `UploadMeta`, a progress bar, and "Remove" to clear. The
    upload starts when a file is chosen; the form saves the token. Images
    show an inline preview through `?inline=1` (same origin, so the
    existing `img-src 'self'` allows it). No new frontend dependency.

## Alternatives considered

- **Multipart form writes.** Needs `python-multipart` as a required
  dependency and a second body format on every write route, each needing
  its own `extra="forbid"` logic.
- **Storage URLs (signed links to S3 and the like).** Access control would
  move to the storage backend, `visible_rows` could not apply at download
  time, and the CSP would have to allow another origin. A storage may add
  them later through an optional member, as an ADR amendment.
- **Thumbnails.** Need Pillow (an extra) and decoding untrusted images on
  the server. The UI scales the original instead; a later extra can add
  thumbnails.
- **Inline SVG.** SVG is a script-capable document; it is never inline.

## Consequences

- No behaviour change on upgrade: nothing changes until a model declares
  `uploads` and the admin configures a storage.
- New public names: `faststudio.storage` (`Storage`, `LocalStorage`,
  `Upload`, `StorageUnavailable`), `ModelAdmin.uploads`,
  `Admin(storage=...)`, the `pruneuploads` command.
- New threat-model section T12 (stored content, body size, lifecycle).
- Tests: the type sniffing (polyglots, truncated headers, SVG renamed to
  `.png`), the size cap with and without `Content-Length`, path traversal
  and symlink escape in `LocalStorage`, token tampering and replay across
  admins, models and fields, download scope and headers, the delete-after-
  commit ordering, `pruneuploads` with referenced and unreferenced keys, on
  SQLite, PostgreSQL and MySQL.
