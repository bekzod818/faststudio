# ADR-0020: Composite primary keys

- Status: Accepted (2026-12-06, maintainer approval of PR #50, after the
  M33 architect review)
- Date: 2026-12-06
- Builds on: ADR-0009, ADR-0010, ADR-0011, ADR-0014, ADR-0015, ADR-0016.
  Plan: docs/plans/v0.4.md

## Context

FastStudio has refused every model whose primary key spans more than one
column since v0.1 (`registry.py`, `_pk_field()`: "has a composite primary
key, which is not supported yet"). Association classes, the usual shape of
"a membership with a role", have exactly such a key, `(user_id, team_id)`.
They are the main reason the v0.3 plan moved composite keys to v0.4, ahead
of the related panels (ADR-0021).

The single-column assumption runs through the whole stack:

- the `RegisteredModel.pk_field` string;
- the `encode_pk`/`parse_pk` codec and the `{pk}` path segment;
- `Row.pk`;
- the scoped statement builders (`record_statement`,
  `keys_in_scope_statement`, the list tie-breaker);
- action locking (ADR-0015 B9, key order);
- audit keys and `visible_events` (ADR-0016 §11);
- the account guard (ADR-0009);
- escalation and permission sync, where `primary_key[0]` is used without a
  length check;
- the frontend routes.

The maintainer decided on 2026-12-06 that v0.4 supports composite keys on
**models only**. FKs to a composite target, and M2M relations with a
composite side, stay as they are.

## Decision

1. **Registration.**
   - Composite primary keys are accepted.
   - `RegisteredModel` gains `pk_fields: tuple[str, ...]`, in the mapper's
     key order. `pk_field` stays as `pk_fields[0]` and is used only where a
     single key is required (§7).
   - Key columns cannot be excluded, as before.
   - The default `list_display` starts with every key column.

2. **Wire form.**
   - A single-column key keeps its exact form, `encode_pk(value)`. `Row.pk`,
     URLs, `ActionRequest.pks` and audit keys of existing models do not
     change.
   - A composite key is one opaque string. Each part is encoded with
     `encode_pk`. Then `%` becomes `%25`, `,` becomes `%2C` and `/` becomes
     `%2F`, in that order, and the parts are joined with `,`. Example:
     `(7, "admin/ops")` becomes `7,admin%2Fops`.
   - Parsing splits on `,`, then decodes each part in **one pass** that
     accepts exactly three escapes: `%25`, `%2C` and `%2F`, in uppercase.
     Any other `%` sequence, a lowercase escape or a lone `%` makes the key
     unparseable. Chained replaces are not used, because they alias rows:
     undoing them in the encoding order turns `a%252C` (the part `a%2C`)
     into `a,`.
   - Each decoded part is validated with its column's spec, exactly as
     `parse_pk` does for a single key (types and integer ranges).
   - **Canonical form only.** The parsed tuple is encoded again and must
     equal the input string. One parsed key value therefore has exactly one
     URL and one audit key. (The database may still treat two different key
     values as the same row, for example under a case-insensitive collation
     or for decimals and datetimes with offsets; that is as true of single
     keys today.) For example, `07` is refused for an integer part whose
     canonical form is `7`.
   - The number of parts must equal the key's arity. Anything unparseable,
     or not canonical, gives `404` (unparseable keys are not found, as
     today).
   - The model's arity selects the parser. A single string key that
     contains `,` therefore keeps working unchanged.
   - A composite key never contains a raw `/`, and it is never `.` or `..`.
     The frontend still applies `encodeURIComponent` to the whole string
     (`routes.record`).
   - The helpers live in `api/_serialize.py` next to `encode_pk`/`parse_pk`,
     and every caller goes through them.

3. **Contract (additive, `schema_version` "1").**
   - `ModelMeta.pk_fields: list[str]` lists every key column; a single-key
     model has one entry.
   - `ModelMeta.pk_field` stays, documented as the first key column.
   - `FieldMeta.primary_key` already marks each key column.
   - `Row.pk`, `ActionRequest.pks` and the `{pk}` path parameter keep their
     types.

4. **Queries.**
   - `record_statement` filters on every key column.
   - `keys_in_scope_statement` and the action selection use
     `tuple_(*columns).in_(...)`. Row-value `IN` works on PostgreSQL, MySQL
     8 and SQLite ≥ 3.15, and CI covers each.
   - These queries read rows with `execute` and tuples. `session.scalars`
     returns only the first column, so it is not used.
   - Chunks are sized by bound parameters: `500 // arity` keys per
     statement, which keeps old SQLite builds under their limit of 999
     variables. Action selection (`selected_rows_statement`,
     `touch_rows_statement`) is not chunked: it binds up to
     `max_action_keys × arity` parameters, as single keys already bind up to
     `max_action_keys`. SQLite before 3.32 may refuse very large selections;
     this is a known limitation, not a security issue.
   - The list tie-breaker appends every key column, so pagination stays
     stable.
   - `Scope.require_contains` (the ADR-0014 B1 re-check) compares sets of
     key tuples.
   - `dependents_statements` already uses `with_parent()` and needs no
     change.
   - The structural visibility test stays green: no identity-map loads and
     no new inline selects in `api/`.

5. **Actions.**
   - `ActionRequest.pks` entries are parsed with the composite codec and
     de-duplicated as tuples. A duplicate gives `422`, as today.
   - Rows are locked in ascending key-tuple order (ADR-0015 B9).
   - On SQLite, the no-op touch `UPDATE` filters on the tuple of key columns.

6. **Audit.**
   - The event `key` is the wire string (§2).
   - `visible_events` computes the wire form of a composite key in SQL:
     - Each part follows the existing `_wire_key` rules. Integers are cast
       to strings and strings are used as they are. `Enum` (a `String`
       subclass) and every other type make the model fail closed: events
       for its rows in scope stay hidden, as ADR-0016 §11 already does for
       single keys.
     - String parts go through `REPLACE` for the three escapes, `%` first.
     - On MySQL and MariaDB each part is first cast `AS BINARY`, reusing
       `_BinaryKey` per part, so mixed column and connection collations
       cannot raise "Illegal mix of collations". The bytes are those of the
       column's character set; the codec's key is UTF-8. A key column in
       another character set (not `utf8mb4`/`utf8mb3`/ASCII-compatible for
       the stored text) can therefore make its non-ASCII keys miss, so the
       events stay hidden (fail closed), as for single keys.
     - Parts are joined with SQLAlchemy's string `+` operator, not
       `func.concat`, because SQLite has `concat()` only from 3.44.
     - The result goes through the same binary comparison as today
       (`_BinaryKey`).
     - A test on all three dialects checks that the SQL form equals the
       Python codec for parts containing `%`, `,`, `/`, unicode, and empty
       strings.
   - Keys longer than the audit column are still stored as NULL
     (`contrib.audit`).

7. **Single-column keys are still required for:**
   - the `ModelUserBackend` user model (already refused);
   - `FlagAccountGuard` and every model an account guard protects;
   - the user, group and permission models of a `PermissionSchema`. These
     are now explicit `ConfigurationError`s at registration, in escalation
     (`api/_escalation.py`) and in permission sync
     (`api/_permission_sync.py`), instead of silently using
     `primary_key[0]`;
   - both sides of a many-to-many field (ADR-0010 §1, unchanged);
   - the parent of a related panel (ADR-0021).

8. **Unchanged.**
   - An FK whose target has a composite key, and a multi-column FK, stay
     plain values: no picker, no label, no scope check. ADR-0014's note on
     unscoped non-key FKs and the threat-model text stay true.
   - To keep it that way, `Registry.target_of` returns `None` for any model
     with more than one key column. Today it matches a column against
     `fields[pk_field]`, so a single-column FK (or an M2M `target_pk`)
     pointing at the first key column of a composite model would otherwise
     resolve to it, with a picker, labels and a scope check on half of the
     key. A test covers this.
   - A mapped association class over a permission association table is
     still refused by `EscalationRules.check_model`. That check now becomes
     the real protection, because the composite-key refusal no longer hides
     it, and it gets its own test.

9. **Frontend.**
   - Selection, row ids, record routes, query keys and the own-account check
     all use `Row.pk` as an opaque string. Composite keys need no change
     there.
   - The record title shows each key part with its column label, decoded
     from the wire form by one helper with its own unit tests.

### Amendment (M34 review)

- Key-ness comes from the mapper (`mapper.primary_key`), not from
  `Column.primary_key`, so a key the mapper declares without the table
  flagging it is create-only too. This also fixes single keys declared that
  way.
- `EscalationRules.check_model` refuses a composite-key model whose key
  columns reference two different models of the `PermissionSchema` (an
  association class over an undeclared user–group, user–permission or
  group–permission link), since writes to it would bypass the escalation
  rules. A composite key referencing at most one of them is an ordinary
  model. The check sees only `ForeignKey`s declared in the metadata on key
  columns: a surrogate-key association class, a foreign key on a non-key
  column, or one that exists only in the database is accepted, as before
  this ADR. Every link the permission backend reads must be declared in the
  `PermissionSchema` (threat model, known limitations).

### Amendment (1.0.1, #144)

- Decimal key parts are sent in plain positional notation (`10000`), as
  decimal values are. On PostgreSQL with asyncpg, 1.0.0 sent the driver's
  exponent text (`1E+4`). To keep URLs and audit keys from 1.0.0 working
  (ADR-0029 §1.1), a decimal part is also accepted when it equals the
  `str()` text of its parsed value. This alias is input only: one key value
  still has exactly one key string in every response and new audit entry.
  Every other part keeps the strict canonical check. Removing the alias
  would need a deprecation in a minor release and removal in 2.0.

## Consequences

- Association classes can be registered, listed, edited, deleted and used
  in actions and the audit log. With ADR-0021 they appear as related panels
  on both parents.
- No v0.3 app sees a change, with one exception: single key columns declared
  only in `__mapper_args__["primary_key"]` are now treated as keys (see the
  amendment and docs/upgrading.md). Single keys keep their wire form, proven
  by the v0.1.0, v0.2.1 and v0.3.1 compat snapshots.
- An FK to a composite-key model is shown as a plain value. Picking such a
  target with labels is left for a later ADR.
- More query paths now carry tuples. The codec gets property tests:
  round trips, the canonical-form check, and refusal of non-canonical
  escapes (`%2c`, `%41`, a lone `%`, and the aliasing case `a%252C`). The
  CRUD, scope, action and lock-order tests run on SQLite, PostgreSQL and
  MySQL.

## Alternatives considered

- **A JSON array in base64url as the key.** It is unambiguous, but single
  keys would still need their old form for compatibility, giving two
  encodings, and it is unreadable in URLs and audit logs. Rejected in
  favour of a readable form with escaping.
- **One path segment per key part** (`/items/{a}/{b}`). This needs a route
  per arity and breaks the single `{pk}` contract. Rejected.
- **Changing `ModelMeta.pk_field` to a list.** A breaking contract change.
  Rejected: `pk_fields` is added alongside it instead.
