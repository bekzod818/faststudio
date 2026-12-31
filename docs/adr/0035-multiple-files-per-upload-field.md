# ADR-0035: Several files per upload field

- Status: Proposed (2027-01-01, docs/plans/v1.2.md, M88). Before it is
  Accepted, at the start of M88, the maintainer chooses design A or B
  and this ADR is rewritten to the chosen design, with the other moved to
  Alternatives.
- Date: 2027-01-01
- Issue: #140
- Builds on: ADR-0023 (uploads), ADR-0014 (row scope), ADR-0016 (audit),
  ADR-0021 (related panels), ADR-0031 §3–§4 (rate limits, quota)

## Context

An upload field holds one file (ADR-0023 §1). A product gallery needs a
child model with one image per row and one upload, plus one record
create, per image. The Silk Road demo does this with `ProductImage` and a
related panel; filling eight images takes sixteen requests and eight
dialogs.

The issue proposes `Upload(kind="image", multiple=True, max_files=8)`,
backed by a related model or a JSON list of keys.

Much of ADR-0023's safety rests on **one key in one column of one row**:
- the "one key, one row" check on save (§6) is `exists(column == key)`;
- the file lifecycle (§7) deletes an old file only when
  `exists(column == old_key)` is false, unscoped, so a scoped admin never
  deletes a file a hidden row still uses;
- `pruneuploads` (§8) deletes keys that no upload column references;
- the key never leaves the server (§4, T12).

A list in one column breaks the `column == key` test and needs a way to
name one file of the list without revealing its key.

## Decision

Two designs are on the table. **B** keeps ADR-0023's model unchanged;
**A** is the issue's API. This ADR recommends **B** (the architect and
security agree) and describes A in full so the maintainer can choose.

### Design B (recommended): batch uploads into a related panel

No new stored format. The gallery stays a child model with one `Upload`
per row (`ProductImage.image`), shown in a related panel (ADR-0021).

#### B1. Declaration (additive)

- `ModelAdmin.related` (`ClassVar[Sequence[str]]`, ADR-0021 §1) does not
  change; every existing declaration keeps working.
- New option `related_uploads: ClassVar[Mapping[str, str]] = {}`: a
  relationship name to the child's upload field.
- Validated at `register()`, a `ConfigurationError` otherwise:
  - the key is listed in `related`;
  - the field is an `Upload` (single file) on the child model;
  - the child model is registered, and the admin's child create is
    possible (the child's upload field and the parent foreign key are
    writable);
  - every other required child field has a default.
- `related_uploads` is added to `OPTION_NAMES` (ADR-0021 §1).

#### B2. Behaviour

- The panel shows a drop zone. Each dropped file is uploaded through the
  existing upload route (one token each) and a child row is created with
  it, the parent foreign key set, through the existing create route.
- **Not atomic.** One create per file; rows created before a failure
  stay, and the UI reports which files failed.
- **Every request keeps its checks:** CSRF, child create permission, the
  parent foreign key's row-scope check (T9; a scoped admin cannot add
  under a parent they cannot see), the upload's type and size checks,
  the write rate limit (#137) and the quota (#138). A large drop can hit
  the rate limit or the quota part-way; the docs say so, and the UI
  stops at the first `429` or `507` and reports the rest as not added.
- ADR-0023's reference checks, lifecycle, `pruneuploads` and the stored
  key format do not change.
- **Contract (additive):** the related panel's metadata gains the upload
  field's name for batch add (an optional field, null by default).

### Design A: a JSON list in one column

#### A1. Declaration

- `Upload(..., multiple=False, max_files=None)`, both keyword-only and
  additive.
- `multiple=True` needs `max_files` from 1 to 50, and a mapped `JSON`
  column (SQLAlchemy `JSON`, or `JSONB` on PostgreSQL) that is not a key,
  not excluded, has no adapter and no widget. `max_bytes` and `accept`
  apply to each file. `max_files` without `multiple=True` is a
  `ConfigurationError`.

#### A2. What the column stores

A JSON array of upload keys in the existing format (ADR-0023 §2), at most
`max_files`, no duplicates, or SQL `NULL` for none. An empty array is
stored as `NULL`. On read, at most `max_files` string elements that match
the key pattern are used, in order; everything else in a list written
outside the admin is ignored: never served, and never deleted. The
stored key format itself is unchanged (ADR-0029 §1.5).

#### A3. Contract (additive)

- `UploadMeta.max_files: int | None = None`; `null` means a single file.
- **Read:** `[{"name": ..., "ref": ...}, ...]` in stored order, or `[]`.
- **`ref` is opaque.** It is a truncated HMAC, with a key derived from
  the admin secret for this purpose, over `base_url`, the model's
  identity, the field, the record key and the file key. It is resolved
  by recomputing it over the record's current list. The HMAC is
  truncated to at least 128 bits, and `ref`s are compared in constant
  time. A signed token
  (itsdangerous) would sign but not encrypt, so it would carry the key
  to the browser (ADR-0023 §4, T12).
- **Write** (create and PATCH): field omitted is unchanged; otherwise a
  list of items, each an upload token (a new file) or a `ref` (a kept
  file). The list replaces the stored list in the given order. A `ref`
  is accepted only while its key is in the record's current list. A
  stale, other-record, other-field or forged `ref`, a duplicate, or more
  than `max_files` items is `422` on the field, with no detail about
  which check failed.
- **Download:** `GET .../items/{pk}/files/{field}?ref=<ref>`; for a list
  field `ref` is required, for a single field it is refused (`422`). A
  stale, other-record, other-field or forged `ref` is `404`. The rest of
  ADR-0023 §9 applies unchanged.

#### A4. Reference checks on three databases

All built in `query/`, listed in `UNSCOPED_BUILDERS` where unscoped:
- **"One key, one row" on save:** for each new key, `exists` over the
  column's table where the array contains the key: PostgreSQL
  `col @> to_jsonb(:key)` (`JSONB`) or `col::jsonb @> ...` (`JSON`);
  MySQL `JSON_CONTAINS(col, JSON_QUOTE(:key))`; SQLite
  `EXISTS (SELECT 1 FROM json_each(col) WHERE value = :key)`.
- **Lifecycle:** after the commit, each removed key is deleted only if
  no row's array contains it (the same expressions, unscoped).
- **`pruneuploads`:** lists every key in every list column, by reading
  the column in batches.
- On MySQL before 8.0.17 (no multi-valued index) the containment checks
  scan the table; the docs say so.

Each expression is pinned in tests on all three databases, including a
row hidden from the admin that still holds the key.

#### A5. Other rules

- **Uploads:** one token per file, through the existing route; the quota
  (ADR-0031 §4) counts each file.
- **Audit:** changes are recorded as `{"added": [{"name": ...}],
  "removed": [{"name": ...}]}`. This is a new `changes` value form,
  produced only by list fields (`multiple=True`), so no existing field's
  form changes; it is documented with the other stored forms and pinned
  in `tests/stability` (ADR-0029 §1.5). The CHANGELOG lists it under
  **Added**.
- **Export:** names joined with `; `, with T11's formula escaping.
- **Not allowed:** list fields in `search_fields`, `list_filter`,
  ordering; on models of an `AccountGuard` or a `PermissionSchema`.

## Public API added

- **Design B:** `ModelAdmin.related_uploads` and its optional contract
  field. Existing `related` declarations are unchanged.
- **Design A:** `Upload(multiple=..., max_files=...)`;
  `UploadMeta.max_files`; the list read and write forms and the `ref`
  download parameter.

## Alternatives considered

- **Positional indexes instead of `ref`s** (A). A concurrent edit would
  make an index point at another file.
- **Exposing the key's hex part as the reference** (A). ADR-0023 keeps
  keys on the server.
- **A list column of type `ARRAY`** (A). PostgreSQL only.
- **Changing `related` to a mapping** (B). Would break the covered
  `ClassVar[Sequence[str]]` type.

## Consequences

- **Design B:** no change to stored data or reference checks; still one
  create request per image, but no dialog per image; galleries keep
  per-image fields (alt text, order) for free; existing `related`
  declarations are unchanged; T9 and T12 gain the batch-add rows.
- **Design A:** galleries take one field and one save; the reference
  checks become dialect-specific SQL, the riskiest part of the change;
  T11 and T12 gain the list rules.

## Open question (for the maintainer, before M88)

1. **A or B.** This ADR recommends **B**.
