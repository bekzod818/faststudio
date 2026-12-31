# ADR-0034: Parameters for actions

- Status: Proposed (2027-01-01, docs/plans/v1.2.md, M87); becomes
  Accepted at the start of M87, once the audit question (§4) is answered
- Date: 2027-01-01
- Issue: #139
- Builds on: ADR-0015 (actions), ADR-0016 (audit), ADR-0025 (labels),
  ADR-0029 §1.5

## Context

Actions take no input (ADR-0015). "Discount by N %" or "move to category
X" needs one action per value. The Silk Road demo ships fixed "Discount
10 %" and "Discount 20 %" actions. A host page instead loses FastStudio's
permission checks, row scope, locking and audit.

The issue proposes `params={"percent": int}`. A plain type cannot carry
the bounds that make a parameter safe ("1 to 90"), so this ADR uses a
Pydantic model, which FastStudio already depends on and which the host
already knows, restricted to declarative constraints.

## Decision

### 1. Declaring

```python
from pydantic import BaseModel, ConfigDict, Field

from faststudio.actions import action


class DiscountParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    percent: int = Field(ge=1, le=90)


@action(
    label="Discount",
    permission="discount",
    params=DiscountParams,
    param_labels={
        "percent": {"en": "Percent", "uz": "Foiz", "ru": "Процент"},
    },
)
async def discount(request, session, products, *, params: DiscountParams):
    for product in products:
        product.price = product.price * (100 - params.percent) / 100
    return f"{len(products)} prices lowered by {params.percent} %."
```

- **New keyword arguments** on `@action`, both defaulting to `None`, so
  an action without them behaves exactly as in 1.1:
  - `params: type[BaseModel] | None`;
  - `param_labels: Mapping[str, LocalizedText] | None`, validated at
    decoration against the model's field names and like any localized
    label (ADR-0025). Without an entry, `Field(title=...)` is the
    single-language fallback, then the humanized field name.
- **The function** receives the validated model instance as the keyword
  argument `params`. A function declared with `params=` must accept it;
  this is checked at decoration time.
- **Field types** are a closed set, each validated like the matching
  write field type (T5), each optionally `| None`:

  | Type | Rule |
  |---|---|
  | `int` | strict; `bool` refused |
  | `float` | `NaN` and `±inf` refused (FastStudio validates with `allow_inf_nan=False` semantics) |
  | `Decimal` | finite, and within declared digits (`max_digits`/`decimal_places`), as for `Numeric` writes (#176) |
  | `bool` | the write form (JSON boolean) |
  | `date` | the write form (ISO date) |
  | `datetime` | `AwareDatetime` (published as `timezone: true`, stored to UTC) or `NaiveDatetime` (`timezone: false`), with the write rules for each |
  | `str` | `max_length` required, at most 1,000; NUL and lone surrogates refused, as for writes |
  | `Enum` | members with `str` or `int` values only; the wire form is the member name, as for enum fields and #175's canonical text |

- **Constraints** come only from `Field`: `ge`/`le`/`gt`/`lt`,
  `max_length`, `min_length`, `max_digits`/`decimal_places`, and a
  default.
- **Refused at decoration time** with `ConfigurationError`, each with a
  test:
  - any other type (lists, nested models, unions other than `| None`,
    `Any`, custom types with `__get_pydantic_core_schema__`);
  - a `str` without `max_length`; more than 20 fields;
  - a model whose config is not `extra="forbid"`. FastStudio never
    modifies the host's class;
  - any host code in validation: `field_validator`, `model_validator`,
    `Annotated` `BeforeValidator`/`AfterValidator`/`WrapValidator`/
    `PlainValidator`, a custom `__init__`, `model_post_init`, and
    `computed_field`. Validation runs before the row-scope load and the
    object-level checks, so host code there would run on input from a
    caller whose rows have not been checked yet. Allowing it later is
    additive.
- FastStudio validates with `model_validate`, never `model_construct`.

### 2. Contract (additive)

- `ActionMeta.params: list[FieldMeta] | None = None`, in the existing
  `FieldMeta` shape. Only `name`, `label`, `type`, `nullable`,
  `required`, `default`, `has_default`, `max_length`, `min_value`,
  `max_value`, `choices`, `precision`, `scale` and `timezone` carry
  meaning; the rest take their neutral values (`readonly` false,
  `relation` null, and so on). The SPA ignores unknown types as today.
- **Defaults of sensitive-looking parameter names** are not published,
  by the rule that already applies to `FieldMeta` defaults (T5).
- `ActionRequest.params: dict[str, JsonValue] | None = None`:
  - for an action without parameters, `params` absent or `null` is
    accepted, so 1.1 clients keep working; a non-null `params` is `422`
    with `loc: ["params"]` and type `extra_forbidden`;
  - a missing, unknown or bad value is `422 validation_error` with issue
    `loc: ["params", <name>]`, the same issue `type` values as writes,
    and the input never echoed (T5).
- `ActionRequest` stays a closed shape; the pin in
  `tests/integration/security/test_closed_request_shapes.py` gains the
  new field.

### 3. Order of checks

ADR-0015 §6 with one step added. The parameters are validated **after**
the model-level checks (the model's view permission and the action's own
permission) and **before** the keys are loaded and locked. So:
- a caller without permission gets `403` whatever the parameters are (no
  validation oracle for unauthorized callers);
- a parameter `422` is the same whatever keys are sent, so it reveals
  nothing about rows (no row oracle);
- a parameter `422` takes no row locks and never calls the host
  function.

### 4. Audit (the maintainer's question)

The parameters are not field changes, so they do not go into `changes`
(whose keys are frozen, ADR-0029 §1.5). Two designs:
- **A.** A new optional `AuditEvent.params: dict[str, JsonValue] | None
  = None` and a nullable `params` JSON column on `contrib.audit`'s
  table, which ADR-0029 §1.5 allows in a minor with the DDL in the
  CHANGELOG. Custom sinks that ignore the new attribute keep working.
  - The column is neither selected nor written unless an action with
    parameters runs, so a 1.1 table without it keeps working for
    everything else.
  - A startup check fails at `register()` when a parameterised action
    exists and the column is missing; tested against a 1.1 table
    schema.
  - Values of sensitive-looking parameter names are redacted.
- **B.** No audit change in 1.2: the action is recorded as today
  (`action:<name>`), and the docs tell hosts to record parameters
  themselves if they need them. Adding A later is additive.

The architect recommends **B** for 1.2. Either way, values use the wire
form and `str` values are plain-text sanitized and capped like action
messages.

### 5. UI

The confirm dialog renders a small form from `ActionMeta.params` with the
existing form widgets. Labels and values render as text, never as HTML
(T6). An action with parameters always shows the dialog, even without
`confirm`. Errors appear on their field.

## Public API added

- `@action(..., params=..., param_labels=...)`;
- the `params` keyword passed to the action function;
- `ActionMeta.params`, `ActionRequest.params`;
- with audit design A: `AuditEvent.params` and a nullable column on
  `contrib.audit`'s table.

## Alternatives considered

- **`params={"percent": int}`** (the issue). No place for bounds or
  labels; FastStudio would grow its own constraint language.
- **A FastStudio parameter class** (`Param(int, ge=1, le=90)`). The same
  as Pydantic's `Field`, with more public API to keep stable.
- **Localized labels in `json_schema_extra`.** Untyped, unvalidated, and
  a second label mechanism next to ADR-0025's.
- **Forcing `extra="forbid"` on the host's model.** Modifies a class the
  host owns and may use elsewhere.
- **Allowing host validators.** Host code would run before the row-scope
  load and the object-level checks.
- **A host page.** Loses permission, scope, locking and audit.

## Consequences

- Actions can take bounded input with the same safety as writes.
- `tests/stability` pins the new keywords and contract fields
  (condition 3).
- The threat model's T5 (validation, closed shapes), T6 (labels and
  values as text) and T9 (authorization order) mention action
  parameters; T10 too with audit design A.
