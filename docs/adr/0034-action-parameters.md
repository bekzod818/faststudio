# ADR-0034: Parameters for actions

- Status: Proposed (2027-01-01, docs/plans/v1.2.md, M87)
- Date: 2027-01-01
- Issue: #139
- Builds on: ADR-0015 (actions), ADR-0016 (audit), ADR-0025 (labels)

## Context

Actions take no input (ADR-0015). "Discount by N %" or "move to category
X" needs one action per value. The Silk Road demo ships fixed "Discount
10 %" and "Discount 20 %" actions. A host page instead loses FastStudio's
permission checks, row scope, locking and audit.

The issue proposes `params={"percent": int}`. A plain type cannot carry
the bounds that make a parameter safe ("1 to 90"), so this ADR uses a
Pydantic model, which FastStudio already depends on and which the host
already knows.

## Decision

### 1. Declaring

```python
from pydantic import BaseModel, Field

from faststudio.actions import action


class DiscountParams(BaseModel):
    percent: int = Field(ge=1, le=90, title="Percent")


@action(label="Discount", permission="discount", params=DiscountParams)
async def discount(request, session, products, *, params: DiscountParams):
    for product in products:
        product.price = product.price * (100 - params.percent) / 100
    return f"{len(products)} prices lowered by {params.percent} %."
```

- **New keyword argument** `params: type[BaseModel] | None = None` on
  `@action`. With `None` (the default) an action behaves exactly as in
  1.1.
- **The function** receives the validated model instance as the keyword
  argument `params`. A function declared with `params=` must accept it;
  this is checked at decoration time.
- **Field types** are a closed set that the SPA can render and that
  FastStudio already validates strictly:
  - `int`, `float`, `Decimal`, `bool`, `date`, `datetime`;
  - `str`, which must declare `max_length` of at most 1,000;
  - a Python `Enum`;
  - each optionally `| None`.
- **Constraints** come from `Field`: `ge`/`le`/`gt`/`lt`, `max_length`,
  `min_length`, `max_digits`/`decimal_places`, and a default.
- **Labels:** `Field(title=...)` for one language. Localized labels use
  `json_schema_extra={"faststudio_label": {"en": ..., "uz": ...}}`
  (open question 1).
- **Refused at decoration time** with `ConfigurationError`: any other
  type (lists, nested models, unions other than `| None`, `Any`), a `str`
  without `max_length`, more than 20 fields, a model whose config is not
  `extra="forbid"` (FastStudio sets it if the host did not; open question
  2), and validators that are not Pydantic's built-in constraints (a
  custom validator would run host code before the permission check;
  open question 3).

### 2. Contract (additive)

- `ActionMeta.params: list[FieldMeta] | None = None`, in the existing
  `FieldMeta` shape. Only `name`, `label`, `type`, `nullable`,
  `required`, `default`, `has_default`, `max_length`, `min_value`,
  `max_value`, `choices`, `precision`, `scale` and `timezone` carry
  meaning; the rest take their neutral values (`readonly` false,
  `relation` null, and so on). The SPA ignores unknown types as today.
- `ActionRequest.params: dict[str, JsonValue] | None = None`. For an
  action without parameters, a present `params` is `422`
  (`extra="forbid"` behaviour, as for unknown write fields).
- A missing or bad value is `422 validation_error` with issue
  `loc: ["params", <name>]`, the same issue `type` values as writes, and
  the input never echoed (T5).

### 3. Order of checks

Unchanged from ADR-0015 §6, with one step added: the parameters are
validated **after** the model-level permission check and **before** the
locking step. So:
- a caller without permission gets `403` whatever the parameters are (no
  validation oracle for unauthorized callers);
- a `422` on parameters takes no row locks.

### 4. Audit

The parameters are not field changes, so they do not go into `changes`
(whose keys are frozen, ADR-0029 §1.5). Two designs (open question 4):
- **A.** A new optional `AuditEvent.params: dict[str, JsonValue] | None
  = None` and a nullable `params` JSON column on `contrib.audit`'s
  table, which ADR-0029 §1.5 allows in a minor with the DDL in the
  CHANGELOG. Custom sinks that ignore the new attribute keep working.
- **B.** No audit change in 1.2: the action name is recorded as today
  (`action:<name>`), and the docs tell hosts to record parameters
  themselves if they need them.

Either way, values use the wire form and `str` values are plain-text
sanitized and capped like action messages.

### 5. UI

The confirm dialog renders a small form from `ActionMeta.params` with the
existing form widgets. An action with parameters always shows the dialog,
even without `confirm`. Errors appear on their field.

## Public API added

- `@action(..., params=...)`;
- the `params` keyword passed to the action function;
- `ActionMeta.params`, `ActionRequest.params`.
- with audit design A: `AuditEvent.params` and a nullable column on
  `contrib.audit`'s table.

## Alternatives considered

- **`params={"percent": int}`** (the issue). No place for bounds or
  labels; FastStudio would grow its own constraint language.
- **A FastStudio parameter class** (`Param(int, ge=1, le=90)`). The same
  as Pydantic's `Field`, with more public API to keep stable.
- **A host page.** Loses permission, scope, locking and audit.

## Consequences

- Actions can take bounded input with the same safety as writes.
- `tests/stability` pins the new keyword and contract fields.
- The threat model's T9 (authorization) and T5 (validation) mention
  action parameters.

## Open questions (for the M87 review)

1. Localized parameter labels: `json_schema_extra` key, or a
   `labels=` mapping on `@action`.
2. Refuse a model that is not `extra="forbid"`, or force it.
3. Allow host validators (`field_validator`) after the permission check,
   or refuse them.
4. Audit design A (a new optional event attribute and a nullable
   column) or B (no audit change in 1.2).
