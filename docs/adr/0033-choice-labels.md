# ADR-0033: Localized labels for enum choices

- Status: Accepted (2026-12-25, maintainer approval of PR #162 at
  `e528723`, after the M74 architect review, docs/plans/v1.1.md);
  erratum M81, see the end
- Date: 2026-12-25
- Issue: #143

## Context

Host labels can be given per locale (ADR-0025): `name`, `name_plural`,
`column_labels`, action labels and widget titles. Enum choices cannot. In
1.0, introspection labels each choice with `humanize(member.name)`, and
`/meta` passes that label through untranslated. In the Uzbek and Russian
admin, a status therefore shows "Published" in lists, filters, forms and
charts.

The only way to change these labels today is a `FieldAdapter` with
`choices`. It has one language only, and it takes the field out of
dashboard widgets.

## Decision

### 1. The option

```python
class ProductAdmin(ModelAdmin, model=Product):
    choice_labels = {
        "status": {
            ProductStatus.PUBLISHED: {
                "en": "Published",
                "uz": "Nashr qilingan",
                "ru": "Опубликован",
            },
            ProductStatus.DRAFT: "Draft",
        },
    }
```

- **Type:** `ClassVar[Mapping[str, Mapping[enum.Enum | str, LocalizedText]]]`.
  `LocalizedText` is the alias that `help_texts` uses (`str | Mapping[str,
  str]`).
  - The outer key is a field name.
  - The inner key is an enum member, or the choice's wire value: the
    member name, or the string of a `sqlalchemy.Enum` declared with
    strings.
  - The value is a label in the ADR-0025 form: a plain string, or a
    mapping by locale.
- **Key matching.**
  - A member key matches that member.
  - A `str` key matches the choice's wire value: the member **name** for a
    Python enum, or the string for a string `sqlalchemy.Enum`.
  - The same choice given twice, once as a member and once as its name, is
    a `ConfigurationError`.
  - For a `StrEnum`, a `str` key equal to a member's `.value` but not to
    its name fails, and the message hints at the member name.
- **Startup checks** (`ConfigurationError` when they fail, `register()`'s
  usual messages):
  - the field must be an enum column of the model;
  - each key must be one of its choices;
  - each label passes `check_localized` and `require_fallback`, the same
    length and character rules as `column_labels`.
- **Coverage.** A choice that is left out keeps its humanized name. Giving
  labels for only some members is allowed.
- **Adapters.** Fields with a `FieldAdapter` keep the adapter's `choices`.
  Naming such a field in `choice_labels` is a startup error, so a field
  never has two sources of labels.

### 2. Where the label is used

- **Server.**
  - The labels are resolved through the same `resolve_label` and
    `translate` path as `column_labels`.
  - `/meta` is built per request (ADR-0025), so `ChoiceMeta.label` comes in
    the request's locale.
  - Wherever the SPA shows a choice, it shows that label: list cells,
    detail, the form select, filters, and dashboard charts with their "Show
    as table" view.
  - Dashboard data that the server labels, such as group-by buckets,
    resolves through the same function.
- **Wire.** Wire values do not change. Filters, writes, exports and stored
  data keep using the member name. Exports keep writing values, as in 1.0;
  only their headers are localized.

## Public API added

- **`ModelAdmin.choice_labels`**, a new option:
  - added to `OPTION_NAMES` and the signature pins;
  - documented in configuration.md and the i18n guide.
- **No contract change.** `ChoiceMeta.label` already exists; only its text
  changes with the locale.

## Alternatives considered

- **Localized adapter choices.** These would mean widening
  `FieldAdapter.choices` to localized labels. Rejected for 1.1:
  - adapters are for fields FastStudio cannot read on its own;
  - asking hosts to write one for every enum column only to translate it
    is the workaround #143 reports.
- **Labels on the Python enum**, through a `__faststudio_labels__` hook.
  Rejected: it reaches into host model code, and the same enum may need
  different labels in two admins.

## Erratum (M81, 2026-12-30)

Approved by the maintainer on 2026-12-30 (the M81 PR), after the M81
architect review.

§1 "Startup checks" lists fewer refusals than `register()` makes since
M80 (`_choice_labels` and `_choice_wire` in `faststudio/registry.py`,
pinned by `tests/unit/test_choice_labels.py`). The list is read as
follows. No public name changes. Nothing §1 names as allowed (member
keys, wire-value keys, partial coverage, enums behind a `TypeDecorator`)
is refused: the additions settle cases §1 left open, before any release
shipped the option. Every addition fails at startup with
`ConfigurationError`, the safe direction.

**§1, the field.** "The field must be an enum column of the model" also
refuses, each with its own message:
- an unknown field, and a key that is not a `str`;
- a field in `exclude`, as for `column_labels` and `help_texts`;
- a relationship, and a many-to-many field;
- an Enum **foreign key**. Its values are keys of another table, so it
  has no choices of its own; since #172 it is a `foreign_key` field, not
  an `enum` one. A foreign key of another type is "not an enum column".

An enum behind a `TypeDecorator` is an enum column and is accepted.

**§1, the shape.** The option must be a mapping, and each field's value
must be a **non-empty** mapping. An empty inner mapping is refused: it
labels nothing and is most likely a mistake.

**§1, key matching.** In addition to the rules listed:
- A key must be an enum member or a `str`; anything else is refused.
- A member of another enum class is refused ("not a member of").
- A member key on a `sqlalchemy.Enum` declared with strings is refused:
  its choices are the strings, and the message lists them.
- A `str` key is first matched against the wire values (member names).
  Only a key that matches none of them is compared with the members'
  values.
- The value hint applies to every Python enum whose member has that value,
  not only to a `StrEnum`: a `str` key equal to a member's `.value` but to
  no member name fails, and the message names the member and its name.
- A member given once as itself and once as its name is refused for every
  Python enum, `StrEnum` included.

Contract impact: none. `schema_version` stays "1".
