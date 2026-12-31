# ADR-0035: Several files per upload field

- Status: Proposed (2027-01-01, docs/plans/v1.2.md, M88); open question 1
  must be answered before M88 starts
- Date: 2027-01-01
- Issue: #140
- Builds on: ADR-0023 (uploads), ADR-0014 (row scope), ADR-0016 (audit),
  ADR-0021 (related panels), ADR-0031 §4 (quota)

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
- `pruneuploads` (§8) deletes keys that no upload column references.

A list in one column breaks the `column == key` test, so this ADR must
say how each of these works with a list, on SQLite, PostgreSQL and MySQL.

## Decision

Two designs are on the table. **A** is the issue's API; **B** keeps
ADR-0023's model unchanged. This ADR recommends **B** and describes A in
full so the maintainer can choose (open question 1).

### Design A: a JSON list in one column

#### A1. Declaration

- `Upload(..., multiple=False, max_files=None)`, both keyword-only and
  additive.
- `multiple=True` needs `max_files` from 1 to 50, and a mapped `JSON`
  column (SQLAlchemy `JSON`, or `JSONB` on PostgreSQL) that is not a key,
  not excluded, has no adapter and no widget. `max_bytes` and `accept`
  apply to each file.
- `max_files` without `multiple=True` is a `ConfigurationError`.

#### A2. What the column stores

A JSON array of upload keys in the existing format (ADR-0023 §2), at most
`max_files`, no duplicates, or SQL `NULL` for none. An empty array is
stored as `NULL`. Every element read back is matched against the key
pattern; an element that does not match is ignored (it reads as absent,
is never served and never deleted), as for a single field today. The
stored key format itself is unchanged (ADR-0029 §1.5).

#### A3. Contract (additive)

- `UploadMeta.max_files: int | None = None`; `null` means a single file.
- **Read:** a list field's value is `[{"name": ..., "ref": ...}, ...]` in
  stored order, or `[]`. `ref` is an opaque, signed reference to one
  stored file (itsdangerous, the admin secret, a salt with the admin's
  `base_url`, binding the model, field, record key and file key). The
  key itself never leaves the server, as today.
- **Write** (create and PATCH): field omitted is unchanged; otherwise a
  list of items, each either an upload token (a new file) or a `ref`
  from this record's current value (a kept file). The list replaces the
  stored list in the given order. Anything else, a `ref` from another
  record or field, a duplicate, or more than `max_files` items is `422`
  on the field, with no detail about which check failed.
- **Download:** `GET .../items/{pk}/files/{field}?ref=<ref>`; for a list
  field `ref` is required, for a single field it is refused (`422`). The
  rest of ADR-0023 §9 applies unchanged.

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
  the column in batches (no containment query per stored key).

Each expression is pinned in tests on all three databases, including a
row hidden from the admin that still holds the key.

#### A5. Other rules

- **Uploads:** one token per file, through the existing route and its
  per-admin slot; the UI uploads files one after the other. The quota
  (ADR-0031 §4) counts each file.
- **Audit:** changes are recorded as `{"added": [{"name": ...}],
  "removed": [{"name": ...}]}`, the shape many-to-many fields already
  use, so the frozen `changes` shape gains no new form.
- **Export:** names joined with `; `.
- **Not allowed:** list fields in `search_fields`, `list_filter`,
  ordering; on models of an `AccountGuard` or a `PermissionSchema`.

### Design B: a related model with batch uploads

No new stored format. The gallery stays a child model with one `Upload`
per row (`ProductImage.image`), shown in a related panel (ADR-0021). The
change is in the panel:
- `ModelAdmin.related` entries may name a child upload field for
  **batch add**: the panel shows a drop zone; each dropped file is
  uploaded (one token each) and a child row is created with it, one
  request per file, through the existing create route with all its
  checks.
- Public API: one option on the related panel declaration (for example
  `related = {"images": {"batch_upload": "image"}}`), its contract field
  and the SPA work. ADR-0023's reference checks, lifecycle and
  `pruneuploads` do not change.

## Public API added

- **Design A:** `Upload(multiple=..., max_files=...)`;
  `UploadMeta.max_files`; the list read and write forms and the `ref`
  download parameter.
- **Design B:** one option on the related panel declaration and its
  contract field.

## Alternatives considered

- **Positional indexes instead of signed `ref`s.** A concurrent edit
  would make an index point at another file.
- **Exposing the key's hex part as the reference.** ADR-0023 keeps keys
  on the server; a signed `ref` keeps that.
- **A list column of type `ARRAY`.** PostgreSQL only.

## Consequences

- **Design A:** galleries take one field and one save; the reference
  checks become dialect-specific SQL, the riskiest part of the change;
  T12 gains the list rules.
- **Design B:** no change to stored data or reference checks; still one
  create request per image, but no dialog per image; galleries keep
  per-image fields (alt text, order) for free.

## Open questions (for the maintainer, before M88)

1. **A or B.** A matches the issue's API; B keeps ADR-0023's "one key,
   one row" model and needs no dialect-specific reference SQL. This ADR
   recommends **B** unless the one-field form matters to users.
2. With A: whether `JSON` columns on MySQL older than 8.0.17 (no
   multi-valued index) need a documented performance note for the
   containment checks.
