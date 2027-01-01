# ADR-0020: Composite primary keys

- Status: Accepted (2026-12-06, maintainer approval of PR #50, after the
  M33 architect review); amendments M34 and 1.0.1; amendment 1.2 (M84)
  proposed, see the end of the Decision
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

### Amendment (1.2, M84: Enum and Boolean keys, #175; integer ranges, #197)

- **Status of this amendment:** Proposed (2027-01-01, M84,
  docs/plans/v1.2.md §2.1). It becomes part of the Decision once the
  architect has reviewed it and the maintainer has approved it, before
  any M84 code. Maintainer decisions it records: #175 audit option (a);
  #197 item 6 with item 4 (item 4 has not shipped in a 1.1.x patch).
- **Public API:** no new public name, no new option, no contract change.
  `Row.pk`, `ChoiceMeta.value`, `FilterMeta.choices` and the `{pk}` path
  parameter keep their types, and `schema_version` stays `"1"`. What
  changes is documented behaviour: the text of some keys, the published
  integer bounds of some columns, and which audit events
  `faststudio.audit.visible_events` selects. Full review path, conditions
  1, 2, 3 and 5; the architect reviews.

#### A. Enum and Boolean key text (#175)

**The problem.** `encode_pk` falls back to `str(value)`, and
`query/_keys.parse_key` has no parser for `enum` or `boolean`. For a key
column (or key part) of either type:

- `Row.pk`, the choices endpoint's `value`, the keys of
  `Row.many_labels` and the key fallback of relation and dashboard labels
  are `str(value)`. For a Python enum that depends on the class:
  `"Medal.GOLD"` for a plain `Enum`, the value for a `StrEnum` or an
  `IntEnum` (`"gold"`, `"1"`), anything for a custom `__str__`. For a
  Boolean it is `"True"` or `"False"`.
- No key route can parse any text for these columns, not even the text
  FastStudio itself sends. `GET`, `PATCH` and `DELETE items/{pk}`,
  `choices?value=` and `related_to=…&parent=` answer `404`;
  `ActionRequest.pks` answers `422`. This also holds for a string
  `sqlalchemy.Enum` declared without a Python class, whose `str(value)`
  already is the choice.
- The SPA picker writes the choices `value` into the foreign key, so an
  Enum or Boolean foreign key to such a model cannot be set from the SPA
  (`422`; API clients that send the member name have worked since #172).
  The many-to-many labels are keyed by a text the values never match.

**1. Canonical key text.** For a column whose base type is a
`sqlalchemy.Enum` (also behind a `TypeDecorator`, and also when the key
column is itself a foreign key with an Enum `value_type`):

- the key text is the member name, which is the field's wire form
  (`encode_value`); for a string Enum without a class, the string;
- the parser accepts exactly a name the column's Enum type defines:
  `enum_class[raw]` with `member.name == raw`, or `raw in type.enums`.
  An alias name, another case, the value of a `StrEnum` or `IntEnum`,
  and the 1.1 text (`Medal.GOLD`) are not canonical and are refused.

For a column whose base type is `sqlalchemy.Boolean`:

- the key text is `true` or `false`, the text the `boolean` list filter
  already uses (the field's wire form is the JSON boolean);
- the parser accepts exactly `true` and `false`. `True`, `TRUE`, `1`,
  `0`, `yes` and surrounding spaces are refused.

Both rules apply to a single key and to each part of a composite key. A
composite part is escaped and parsed as §2 says, and the round-trip check
there stays as it is: one key value has exactly one key string. The
encoder is fed the key value as the ORM returns it (an enum member, a
string for a string Enum, a `bool`). If a host set the attribute to a
name instead of a member, the encoder normalises it through the column's
Enum type, so the text does not depend on how the attribute was set.

A row whose stored value has no canonical text cannot be addressed by URL
and answers `404`, as before. Examples: an Enum value outside the type's
choices, written outside the admin; a Boolean stored as `2` in a MySQL
`TINYINT(1)`, which the ORM reads as `True`, while `true` binds `1`.
Neither can be written through the admin.

**2. Where the canonical text is used.** All of the following go through
`encode_pk`/`encode_key` and the parsers in `query/_keys.py`; no route
gets its own codec:

- `Row.pk`, record URLs, `ActionRequest.pks`, the related panel's
  `parent`;
- the choices endpoint: each item's `value` and the `?value=` lookup
  (still parsed with the target's key type, ADR-0032 erratum);
- the keys of `Row.many_labels`, which then match the many-to-many values
  (already encoded with `encode_value`: member names, JSON booleans);
- the key fallback of relation labels and of dashboard group labels,
  used only when no label is found. A dashboard point's `key` does not
  change: it is a field value, encoded with `encode_value` (member names),
  as `tests/compat/test_v1_1_2.py` pins ("Products by status").

**3. Foreign-key and many-to-many values are unchanged.** They are field
values, not key strings: an Enum foreign key is written and returned as
the member name, a Boolean foreign key as a JSON boolean, and each
many-to-many key is typed like the target key (ADR-0010). The SPA
converts a picked choice to the value type of the relation:
`true`/`false` become JSON booleans for a Boolean foreign key, and an
Enum name is sent as it is. This is a frontend change, not a contract
change.

**4. The `choice` filter on an Enum or Boolean foreign key.** It keeps
its kind `choice` (ADR-0032 erratum). In 1.1 it accepts only `null`;
from 1.2 its `FilterMeta.choices` come from the foreign-key column's
type:

- for an Enum, the member names with the labels of `enum_choices`.
  `choice_labels` still refuses an Enum foreign key (ADR-0033 erratum);
- for a Boolean, `true` and `false`, labelled from the server's message
  catalogs. Their new `en`, `ru` and `uz` catalog keys land in the same
  code PR.

A filter value must be one of these choices, or `null` on a nullable
column; anything else, the 1.1 text included, is `400 invalid_query`. An
Enum value is bound as the member and a Boolean value as a `bool`, with
bound parameters in `query/` only. The values equal the canonical key
text, so a value picked from the target's choices endpoint is a valid
filter value.

**5. Export is unchanged.** Export writes field values, never `Row.pk`.
Enum key columns are exported as member names and Boolean key columns
as `true`/`false`, as in 1.1.

**6. Audit: option (a), the 1.1 stored form.** ADR-0029 §1.5 covers the
values FastStudio writes. Events written before 1.2 carry the key as
§6 and `encode_pk` wrote it, so:

- **Writing.** An audit event's `key` keeps the 1.1 form. For an Enum
  part it is the member's 1.1 text (for a string Enum, the string); for a
  Boolean part it is `True` or `False`. Every other part is written as
  before. A composite key escapes each part and joins the parts with `,`,
  as §6 says.
  - **One table per column, built at `register()`.** For each Enum key
    column, `register()` builds a member → text table, each text computed
    with `str(member)`, never `format()` or an f-string: the `format()`
    of mixed-in enums changed in Python 3.12, while `str()` gives the 1.1
    text on every supported Python (3.11–3.14).
  - The writer, one private helper in `api/_audit.py`, looks the member
    up in that table and never calls `str()` at request time, so a
    `__str__` changed after `register()` changes nothing. It sees the key
    value, not the canonical text, so it needs no reverse lookup.
  - A member that is not in the table (for example, an enum class
    extended after `register()`) fails closed: the event's key is stored
    as `NULL`, as for a key longer than the audit column.

  Events written by 1.1 and by 1.2 for the same row therefore carry the
  same key, and stored events are never rewritten.
- **Matching (`visible_events`).** For a model whose `visible_rows`
  scopes it, the SQL wire form from §6 gets two more part types. 1.1
  hid the events of these models from scoped admins (fail closed, §6 and
  ADR-0016 §11); 1.2 shows the events of rows in scope. This **widens
  T10 visibility from fail-closed to scope-exact for Enum and Boolean
  keys** (ADR-0016 §11), following the maintainer's option (a). Before
  any of this code merges, the security tests prove both directions on
  SQLite, PostgreSQL and MySQL: events of in-scope rows are visible and
  events of out-of-scope rows are hidden.
  - an Enum part is a `CASE` on the key column with one branch per
    member, taking its text from the `register()` table. The member is
    bound through the column's own Enum type (native enums,
    `values_callable` and `TypeDecorator`s bind as writes do), and the
    result is the member's stored text, with the §2 escapes applied in
    Python for a composite part. A stored value that is not a member
    gives `NULL`, which matches no event. On MySQL and MariaDB the
    comparison uses a binary collation (`BINARY col`, or
    `col COLLATE <binary collation>`), so a stored non-member such as
    `gold` or `GOLD ` gives `NULL` exactly, not the text of `GOLD`;
  - a Boolean part is
    `CASE WHEN col = true THEN 'True' WHEN col = false THEN 'False' END`.
    A MySQL `TINYINT(1)` holding `2` gives `NULL`, so that row's events
    stay hidden and it cannot make the events of the row holding `1`
    visible. No admin write path can produce an event for a row whose
    stored Boolean is not 0 or 1: §1 makes such rows unaddressable, and
    URL, action and `parent` keys parse `true` and bind `1`. A later
    feature that writes events from loaded rows (cascades, bulk changes)
    must check this again;
  - the result goes through `_BinaryKey` per part and for the whole key,
    as today. Every literal is a bound parameter; no SQL text is built
    from member names or from input.
- **Fail closed.** The model's events stay hidden from scoped admins,
  as in 1.1, and `register()` logs a warning naming the model and the
  column, when building the table for an Enum key column finds:
  - two members with the same `str()`, for example through a custom
    `__str__`, so their 1.1 events cannot be told apart;
  - a `__str__` that raises, or that returns something other than a
    `str`.

  The texts are computed once, at `register()`, so a `__str__` cannot
  change them at request time. A key longer than the audit column is
  stored as `NULL`, as today (`contrib.audit`).
- **What the audit list shows.** The `key` column shows the stored form
  (`Medal.GOLD`, `7,True`), in old and new events alike. Search on `key`
  is unchanged. docs/auth.md ("Audit log") gives the canonical-to-stored
  mapping for Enum and Boolean keys, and says why the audit key differs
  from `Row.pk` for these types. Showing the canonical key next to the
  stored one is decided against for 1.2: it would add a response field
  or change what `key` means, and the mapping table suffices. It can be
  added later, additively, if asked for.
- **Rejected:** (b) writing the canonical form and matching both forms,
  because the same row would have two keys in the log and SIEM rules
  would need both; (c) writing the canonical form and documenting the
  split, because it breaks ADR-0029 §1.5 for rules built on 1.x keys;
  rewriting stored events, which is not proposed (plan §2.1).

**7. Why a minor, and no input alias.** A visible `Row.pk` value (and
the choices `value`) changes for Enum keys with a Python class and for
Boolean keys. The 1.1 text never resolved on any route, so no working
client or bookmark depends on it. This is the difference from the 1.0.1
amendment (#144), whose old decimal text did work: the 1.1 text is not
accepted as an input alias, because keeping it would give one key value
two key strings. The change ships with a **Changed** entry and an
upgrading note (§C). There is no backport.

#### B. Integer ranges: one function, exact MySQL widths, `UNSIGNED` (#197)

**8. One range function.** `introspection/_fields.int_range` becomes the
only source of integer bounds. #191's `_int_bounds` in `query/_keys.py`
(and its `_MYSQL_INTEGERS`) folds into it and is removed. Field specs
(`min_value`/`max_value`, and so `/meta`, the write schema and relation
filter values), URL and composite key parts, and the foreign-key and
many-to-many key check (`column_holds`) all call it, so they cannot
disagree again.

**9. The ranges.** By the column's base type:

| Type (resolved for the bound database) | Signed | `unsigned=True` |
|---|---|---|
| `mysql.TINYINT` | −2⁷ … 2⁷−1 | 0 … 2⁸−1 |
| `SmallInteger`, `mysql.SMALLINT` | −2¹⁵ … 2¹⁵−1 | 0 … 2¹⁶−1 |
| `mysql.MEDIUMINT` | −2²³ … 2²³−1 | 0 … 2²⁴−1 |
| `Integer`, `mysql.INTEGER` | −2³¹ … 2³¹−1 | 0 … 2³²−1 |
| `BigInteger`, `mysql.BIGINT` | −2⁶³ … 2⁶³−1 | 0 … 2⁶⁴−1 |

`mysql.INT` is an alias of `mysql.INTEGER`.

- `UNSIGNED` is read from the type the column has on the database the
  model is bound to, as #179 determines it at `register()`: the declared
  type's variant for that dialect (`with_variant`), else the declared
  type. `unsigned=True` counts only on a `sqlalchemy.dialects.mysql`
  integer type resolved for MySQL or MariaDB.
  - So `BigInteger().with_variant(mysql.BIGINT(unsigned=True), "mysql")`
    is unsigned on MySQL and signed elsewhere.
  - A `mysql.INTEGER(unsigned=True)` used on another database is checked
    as the signed integer that database creates.
  - When FastStudio cannot tell the database, the declared type decides.
    The #179 startup warning names the model only if one of its integer
    columns declares a MySQL integer type with `unsigned=True`, directly
    or as a `with_variant` variant; a column with generic types only gets
    no warning, since its range is the same on every database.
  - A generic `Integer` mapped onto an `INT UNSIGNED` column, with no
    MySQL variant, stays signed. The docs say so, and tell hosts to
    declare the MySQL type, directly or through `with_variant`, to get
    the unsigned range.
  - `column_holds` uses the same resolution.
- `TINYINT` and `MEDIUMINT` get their exact ranges. In 1.1.2 they count
  as 32-bit.
- `/meta` publishes bounds only within ±(2⁵³−1), as today. For
  `BIGINT UNSIGNED` it publishes `min_value` 0 and `max_value` `null`.
- The integer key pattern widens from 19 to 20 digits, the length of
  2⁶⁴−1. The range check stays, so every other type refuses such a key
  as before.

**10. What changes for these columns.**
- `/meta` publishes the ranges above, where 1.1 published the 32-bit
  signed range (or the 16-bit range for `mysql.SMALLINT`).
- For an unsigned column, a URL key above the signed maximum now
  resolves; a negative URL key is `404` before any SQL; a write above
  the signed maximum is accepted; a negative write is
  `422 validation_error` with issue type `value_error` instead of
  reaching MySQL.
- For `TINYINT` and `MEDIUMINT`, a key or write outside the exact range
  is refused before any SQL: `404` for a URL key, `422 value_error` for
  a write, `422 foreign_key` for a foreign-key or many-to-many value,
  `400 invalid_query` for a relation filter. In 1.1.2 these reached
  MySQL: a write was `422` with issue type `database`, or was silently
  clamped under a non-strict `sql_mode`. This is stricter than 1.1.2's
  32-bit fallback, and the upgrading note says so.
- A MySQL unsigned type used on another database (a misuse): in 1.1.2,
  `column_holds` took the unsigned range from the declared type, so a key
  above the signed maximum could reach that database's driver and fail
  there. From 1.2 it is checked against the signed range and refused
  before any SQL (`404`, or `422 foreign_key`). This tightening affects
  only that misuse.

**11. When the database cannot be determined.** The declared type
decides, and the #179 startup warning fires only as §9 says: for a model
with an integer column that declares a MySQL integer type with
`unsigned=True`, directly or as a `with_variant` variant.

#### C. Upgrading notes (1.1 → 1.2)

- `Row.pk`, the choices `value`, the keys of `many_labels` and key
  fallback labels for Enum keys with a Python class and for Boolean keys
  change from `str(value)` to the member name or `true`/`false`. String
  Enum keys keep their text; they now resolve too. A client that stored
  such a `pk` must read it again; the old text was never accepted.
- Audit event keys do not change. For a model scoped by `visible_rows`,
  admins now see the events of in-scope rows with Enum or Boolean keys,
  which 1.1 hid.
- The `choice` filter on an Enum or Boolean foreign key now lists the
  type's values and accepts them.
- MySQL and MariaDB: `/meta` bounds, URL keys and write validation of
  `TINYINT`, `MEDIUMINT` and any `UNSIGNED` column declared with the
  MySQL types, directly or through `with_variant`, change as §10 says.
  A generic `Integer` with no MySQL variant stays signed.

#### D. Threat model rows (updated in the M84 PR)

- **T4 injection:**
  - the Enum and Boolean key parsers accept only canonical text and do
    a lookup in the column's own choices, never build SQL text, and
    answer `404` (`422` in `ActionRequest.pks`) otherwise;
  - the integer ranges come from one function;
  - the 20-digit pattern is still bounded by the range check;
  - the `TINYINT`/`MEDIUMINT` wording ("which only lets MySQL compare
    exactly") is tightened (#197 item 4).
- **T10 audit:**
  - keys keep the 1.1 stored form, from a member → text table built at
    `register()` with `str(member)`; a member not in the table is
    stored as a `NULL` key;
  - visibility widens from fail-closed to scope-exact for Enum and
    Boolean keys (ADR-0016 §11, option (a)): scoped visibility maps
    members and booleans to that form in SQL with bound literals, using
    a binary collation for Enum parts on MySQL and MariaDB;
  - fail closed: an ambiguous `str()`, a `__str__` that raises or
    returns a non-`str`, a stored value that is not a member, and a
    non-0/1 Boolean;
  - no admin write path produces an event for a row whose stored Boolean
    is not 0 or 1.

#### E. Tests (M84 acceptance)

- **Codec, unit and property tests.** Round trip and canonical-only
  parsing per type, single and composite, beside the existing ADR-0020
  property tests:
  - the Enum kinds: plain `Enum`, `StrEnum`, `IntEnum`, custom
    `__str__`, string Enum without a class, `values_callable`, behind a
    `TypeDecorator`, and a key column that is also a foreign key;
  - Booleans;
  - composite keys mixing these with integer and string parts, and
    string Enum choices containing `%`, `,` and `/`;
  - refusals: the 1.1 text, alias names, other cases, `StrEnum` and
    `IntEnum` values, `True`, `1`, `0`, spaces, the empty string, and
    non-canonical escapes.
- **HTTP, on SQLite, PostgreSQL and MySQL:**
  - `items/{pk}` `GET`, `PATCH` and `DELETE`;
  - actions, and `pks` carrying the 1.1 text (`422`);
  - the choices list and `?value=`, and the related panel `parent`;
  - many-to-many values and `many_labels`;
  - a foreign-key write of a choices value;
  - the Enum and Boolean foreign-key `choice` filter: allowed values,
    `null`, and refused values (the 1.1 text included);
  - export cells unchanged, and dashboard label fallbacks.
- **Audit** (in `tests/integration/security`, a protected path):
  - new events carry the 1.1 form for every Enum kind, for Booleans and
    for composite keys;
  - the 1.1-form test runs on every Python in the CI matrix. It pins
    `str()` for a plain `Enum`, a `(str, Enum)` mix-in, `StrEnum`,
    `IntEnum` and a custom `__str__`;
  - events seeded in the 1.1 form and events written by 1.2 are both
    visible to a scoped admin when the row is in scope, and both hidden
    when it is not, on SQLite, PostgreSQL and MySQL;
  - a `__str__` changed after `register()`: the event key is still the
    register-time text, and the event stays hidden when its row is out
    of scope;
  - the fail-closed cases:
    - a non-injective `__str__`, and a `__str__` that raises or returns a
      non-`str`, each with the log line;
    - a member missing from the table, stored as a `NULL` key;
    - a stored non-member, including a MySQL test with a stored `gold`
      non-member (binary collation);
    - a MySQL Boolean stored as `2`;
  - the existing "SQL form equals the Python codec" test is extended to
    Enum and Boolean parts on all three dialects.
- **SPA:**
  - codec unit tests for a Boolean foreign key;
  - a Playwright E2E that picks an Enum foreign key, saves, and reopens
    the record with its label shown.
- **MySQL** (the MySQL suite), for `TINYINT`, `SMALLINT`, `MEDIUMINT`,
  `INT` and `BIGINT`, signed and `UNSIGNED`:
  - the bounds in `/meta`;
  - URL keys at each bound and one past it;
  - writes at and past each bound;
  - the foreign-key and many-to-many key check;
  - relation filter values;
  - a generic `Integer` on an `INT UNSIGNED` column stays signed;
  - `with_variant(mysql.…(unsigned=True), "mysql")` is unsigned on MySQL,
    and the same model is signed on SQLite and PostgreSQL;
  - a MySQL unsigned type used on PostgreSQL: a key above the signed
    maximum is refused before any SQL (`404`, or `422 foreign_key`),
    never a `500`;
  - a session maker without a bind and generic integer types only: no
    FastStudio log record.

  `int_range` also gets unit tests that need no database.
- **Gates.** The v0.1.0–v1.1.2 compat snapshots and the stability pins
  stay green unchanged. No snapshot has an Enum or Boolean key or an
  unsigned column; if one turns out to, it changes only with the
  architect's review (ADR-0029 §5).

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
