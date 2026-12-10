# ADR-0021: Related panels (one-to-many and association objects)

- Status: Accepted (2026-12-06, maintainer approval of PR #50, after the
  M33 architect review)
- Date: 2026-12-06
- Builds on: ADR-0003, ADR-0010, ADR-0011, ADR-0014, ADR-0020.
  Plan: docs/plans/v0.4.md

## Context

FastStudio shows many-to-one FKs as pickers and plain M2M relations as a
multi-select (ADR-0010). It has no view of a record's children: an order's
lines, or a team's memberships with their role. The only trace of
one-to-many relations is the delete-time `409` check (`dependents_statements`).

ADR-0010 deferred association objects (a link table with extra columns)
until inline editing existed. With composite keys (ADR-0020), an
association class is an ordinary registrable model; what is missing is a
way to see and edit it from either parent.

The maintainer chose (2026-12-06) **related panels**, not a nested atomic
save. Child rows are written through the child model's existing endpoints,
so every v0.3 check (permissions, `visible_rows`, the B1 re-check, the
account guard, escalation and audit) applies unchanged, and there is no
second write path to secure.

## Decision

1. **Declaration.** `ModelAdmin.related = ("lines", "memberships")` names
   relationships of the parent model. This is a new option, added to
   `OPTION_NAMES`. Registration validates every name; a failure is a
   `ConfigurationError` that names the option. The rules:
   - It is a one-to-many relationship (`MANYTOONE` and `secondary`
     relationships are refused, the latter pointing to `many_to_many`).
   - The relationship's target class is exactly a registered model class
     of the same `Admin`, not a subclass or base of one. This is checked
     when the registry is complete, like `target_of`.
   - The join is one FK column of the child, equal to the parent's
     single-column primary key. Composite-key parents and custom join
     conditions are refused in v0.4.
   - That FK column is neither excluded nor read-only in the child's admin,
     so a child can be created for the parent.
   - Names are unique.
   - The parent must be a regular model; guarded and `PermissionSchema`
     models are allowed as parents (their child models are separate
     registrations with their own checks).

2. **Contract (additive).**
   - `ModelMeta.related: list[RelatedMeta]`, always present; empty when no
     panel applies.
   - `RelatedMeta` has `name`, `label` (the child's plural name),
     `target_identity` and `fk_field`.
   - The list is filtered per request to the child models the admin may
     view (`viewable()`). A child that is hidden from the admin is absent,
     so no panel and no hint reveal it.

3. **Reading children.**
   - The existing list route of the child model,
     `GET /models/{child}/items`, accepts two new parameters that must
     appear together: `related_to=<parent identity>.<relationship name>`
     and `parent=<parent pk>`. Both are allowlisted in `parse_list_params`.
     An unknown pair, one without the other, or a relationship not declared
     in `related` gives `400`, as other bad parameters do.
   - The parent goes through exactly the checks `retrieve_item` applies
     (`api/models.py`):
     1. `require(parent, "view")`. If the parent model is not viewable, the
        answer is `403`, as on the parent's own list.
     2. `load_or_404` within the parent's `visible_rows`.
     3. The object-level `allowed(parent, "view", obj)`.
   - A missing parent, a hidden parent, and one refused by the object hook
     all give the same `404`. A panel therefore cannot be used to probe
     hidden parents or a `has_view_permission` hook.
   - The child list then adds `fk == parent key` to the child's own
     permission check, `visible_rows`, search, filters, ordering and
     pagination.
   - The query budget equals an ordinary list plus the one parent load.
     `tests/integration/api/test_query_budget.py` pins it.

4. **Writing children.**
   - There are no new write routes. "Add" opens the child's create page
     with the parent FK filled in; edit and delete use the child's record
     page and routes.
   - The server applies no new rule: a child write is a standalone write,
     with every v0.3 check.
   - The pre-filled FK is a UI convenience. It is shown read-only in that
     form but is still validated server-side like any FK value (existence,
     target scope).
   - Deleting a parent that still has children keeps the v0.1 `409`. v0.4
     has no cascade option.

5. **Frontend.**
   - `RecordPage` renders one panel per `RelatedMeta`. Each panel is a
     compact, paginated list (the child's `list_display`, page size 10)
     with a search box when the child has `search_fields`, and row links to
     the child's record page. It has an "Add" link only when the admin may
     create the child (`permissions.create`).
   - The child create page accepts `?related_to=…&parent=…`. It pre-fills
     and locks the FK field, and offers a link back to the parent.
   - `invalidateAfterWrite` also invalidates the related lists that include
     the written model, plus the parent's `links`.

6. **Docs.**
   - `docs/configuration.md` documents `related`.
   - `docs/auth.md` notes that panels never widen access.
   - ADR-0010's "Association objects" note points here.

### Amendment (M36)

- Registration has no "all models registered" moment (sub-apps get no
  lifespan events). The child-admin rules (FK visible and writable) are
  checked by whichever `register()` call completes the parent–child pair, in
  either order. A panel whose child class is never registered (or only a
  subclass or base of it is) is left out of `ModelMeta.related` and its
  `related_to` answers `400`, like a foreign key to an unregistered model is
  a plain value (`Registry.target_of`).
- `RelatedMeta.fk_field` is the child's mapped attribute name, which may
  differ from the column name.
- Approved by the maintainer on 2026-12-07 (merge of PR #53).

### UI notes (M37)

- Panels and the prefilled create page use the existing routes only. A
  `related_to`/`parent` pair on the create page that does not name a panel
  of that model opens the plain form; a parent that cannot be loaded shows
  an error instead of the form.
- After deleting a record, the lists of its panels are only marked stale
  (like the links counts), so no request asks for the children of a missing
  parent.

## Consequences

- Children, including association objects with extra columns, are visible
  and editable from the parent's page, with no new write path and no new
  permission rules to review.
- Saves are not atomic across children. Each child save is its own
  transaction, as on the child's own pages. Hosts that need an atomic
  "parent plus lines" save can use an action (ADR-0015).
- A parent with a composite key cannot have panels yet.

## Alternatives considered

- **A nested atomic save** (Django-style inline formsets). This needs a
  nested body schema, per-child permission, scope, guard, escalation and
  audit inside one `writing()` block, plus caps under the 1 MiB body
  limit. Rejected by the maintainer for v0.4 because of the size of the
  security review.
- **A dedicated `/items/{pk}/related/{name}` route.** It duplicates the list
  pipeline. Reusing the child's list route keeps one scoped read path.
