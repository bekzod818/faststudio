"""Validation and storage of registered ``ModelAdmin`` classes (private).

The resolved :class:`RegisteredModel` values are the *only* allowlists used
by request handling (search, filter, sort, writes), so validation here fails
closed: anything ambiguous is a ``ConfigurationError`` at startup.
"""

from __future__ import annotations

import dataclasses
import difflib
import enum
import inspect
import logging
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from sqlalchemy import Column, Enum
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import NoReferenceError
from sqlalchemy.orm import Mapper, RelationshipDirection
from sqlalchemy.orm.exc import UnmappedColumnError

from faststudio._deprecation import is_deprecated_option, renamed_options
from faststudio._files import MAX_KEY_LENGTH
from faststudio._i18n import Text, english_text
from faststudio._i18n.labels import check_localized, require_fallback, resolve_label
from faststudio.actions import DELETE_SELECTED, ActionFunction, Placement, spec_of
from faststudio.auth.capabilities import ACTIONS
from faststudio.exceptions import ConfigurationError
from faststudio.fields import FieldAdapter
from faststudio.introspection._columns import (
    base_type,
    canonical_column,
    is_text,
    mapped_columns,
)
from faststudio.introspection._fields import (
    MAX_HELP_TEXT_LENGTH,
    Choice,
    FieldSpec,
    build_field_spec,
    humanize,
    is_required_column,
    looks_sensitive,
    matching_adapter,
)
from faststudio.introspection._filters import filter_kind, is_composite_key_part
from faststudio.introspection._many import (
    DEFAULT_MAX_RELATED_ITEMS,
    MAX_RELATED_ITEMS_LIMIT,
    ManyToManyField,
    ManyToManyLink,
    NotPlainError,
    is_equality,
    plain_many_to_many,
    references,
)
from faststudio.introspection._types import FieldType, value_type
from faststudio.model_admin import OPTION_NAMES, PERMISSION_HOOKS, ModelAdmin
from faststudio.schemas._dynamic import ManyKeys, WriteSchema, build_write_schemas
from faststudio.storage import Upload

logger = logging.getLogger("faststudio.registry")

_IDENTITY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_ICON = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MAX_ICON_LENGTH = 64
_MAX_NAME_LENGTH = 100
#: `ModelAdmin.help_texts`: a few sentences under a form field, published in `/meta`.
#: Column comments are cut to the same length (introspection `comment_help_text`).
_MAX_HELP_TEXT_LENGTH = MAX_HELP_TEXT_LENGTH
_PERMISSION_KEY = re.compile(r"[a-z][a-z0-9_]{0,40}")
#: Longest permission codename, ``"<identity>.<key>"`` (ADR-0011 §2).
MAX_CODENAME_LENGTH = 100
#: The extra permission `ModelAdmin.can_export` adds (ADR-0022 §2).
EXPORT_PERMISSION = "export"
_DEFAULT_LIST_COLUMNS = 4
# Option names from Django Admin / SQLAdmin that users commonly carry over.
_OPTION_ALIASES: dict[str, str] = {
    "list_per_page": "page_size",
    "column_descriptions": "help_texts",
    "help_text": "help_texts",
    "verbose_name": "name",
    "verbose_name_plural": "name_plural",
    "readonly": "readonly_fields",
    "column_list": "list_display",
    "column_searchable_list": "search_fields",
    "column_filters": "list_filter",
    "column_default_sort": "ordering",
    "column_exclude_list": "exclude",
    "column_details_exclude_list": "exclude",
    "column_export_exclude_list": "exclude",
    "form_excluded_columns": "exclude",
}


def _helper_kind(value: object) -> str | None:
    """Name the kind of a class attribute that could collide with a future hook, or None."""
    if isinstance(value, classmethod):
        return "classmethod"
    if isinstance(value, staticmethod):  # callable since 3.10: checked before `callable`
        return "staticmethod"
    if isinstance(value, property):
        return "property"
    if isinstance(value, type):
        return "nested class"
    if inspect.isfunction(value):
        return "method"
    return "callable" if callable(value) else None


#: FastStudio's hooks: the public methods, classmethods, ... `ModelAdmin` itself defines.
_MODEL_ADMIN_HOOKS: frozenset[str] = frozenset(
    name
    for name, value in vars(ModelAdmin).items()
    if not name.startswith("_") and _helper_kind(value) is not None
)
#: Returns the dialect name of the engine a model's sessions use, or None if unknown.
_DialectLookup = Callable[[Mapper[Any]], str | None]

#: Public names on a subclass that never get the helper-name warning (ADR-0030, decision 4).
_NOT_HELPERS: frozenset[str] = _MODEL_ADMIN_HOOKS | OPTION_NAMES | frozenset(PERMISSION_HOOKS)
# Options FastStudio deliberately does not support, with the closest alternative.
_UNSUPPORTED_OPTIONS: dict[str, str] = {
    "fields": "use exclude and readonly_fields to control the form",
    "fieldsets": "use exclude and readonly_fields to control the form",
    "form_columns": "use exclude and readonly_fields to control the form",
    "column_details_list": "use exclude to hide fields from the detail view",
    "column_sortable_list": "list_display and ordering columns are sortable "
    "(except json/unsupported)",
    "list_display_links": "rows link to the edit view automatically",
    "list_editable": "inline list editing is not available yet (see ROADMAP.md)",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class ResolvedAction:
    """One validated entry of ``ModelAdmin.actions`` (ADR-0015)."""

    name: str
    label: str
    #: "edit", "delete" or an `extra_permissions` key.
    permission: str
    confirm: str | None
    destructive: bool
    placement: Placement
    #: The host function; None for the built-in `delete_selected`.
    function: ActionFunction | None


#: The built-in bulk delete (it goes through the single-delete path).
DELETE_SELECTED_ACTION = ResolvedAction(
    name=DELETE_SELECTED,
    label=Text("action.delete_selected.label"),
    permission="delete",
    confirm=Text("action.delete_selected.confirm"),
    destructive=True,
    placement="bulk",
    function=None,
)


@dataclass(frozen=True, slots=True)
class RegisteredModel:
    """A validated, resolved ``ModelAdmin``. Request code only reads these values."""

    admin_class: type[ModelAdmin]
    model: type[Any]
    identity: str
    name: str
    name_plural: str
    icon: str | None
    #: The first primary-key attribute (the only one for single-column keys).
    pk_field: str
    #: Every primary-key attribute, in the mapper's key order (ADR-0020).
    pk_fields: tuple[str, ...]
    #: Visible (non-excluded) fields in declaration order -> Column.
    fields: Mapping[str, Column[Any]]
    #: Visible fields in declaration order -> introspected description.
    field_specs: Mapping[str, FieldSpec]
    list_display: tuple[str, ...]
    search_fields: tuple[str, ...]
    list_filter: tuple[str, ...]
    #: (field, descending) pairs.
    ordering: tuple[tuple[str, bool], ...]
    #: Allowlist for client sorting: list_display + ordering, minus json/unsupported.
    sortable_fields: tuple[str, ...]
    readonly_fields: frozenset[str]
    exclude: frozenset[str]
    column_labels: Mapping[str, str]
    #: Opted-in many-to-many fields (`ModelAdmin.many_to_many`), in declaration order.
    #: Kept apart from `fields`, which holds columns only.
    many_to_many: Mapping[str, ManyToManyField]
    page_size: int
    #: Custom permission keys (`ModelAdmin.extra_permissions`) -> description.
    extra_permissions: Mapping[str, str]
    can_create: bool
    can_edit: bool
    can_delete: bool
    #: Generated write schemas (`schemas/_dynamic.py`); only their fields are writable.
    create_schema: type[WriteSchema]
    update_schema: type[WriteSchema]
    #: `ModelAdmin.actions` by name, in declaration order (ADR-0015).
    actions: Mapping[str, ResolvedAction] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )
    #: `ModelAdmin.audit_redact`: fields the audit log redacts (ADR-0016).
    audit_redact: frozenset[str] = frozenset()
    #: `ModelAdmin.related` by relationship name, in declaration order (ADR-0021).
    related: Mapping[str, RelatedPanel] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )
    #: `ModelAdmin.can_export` (ADR-0022); adds the `export` extra permission.
    can_export: bool = False
    #: `ModelAdmin.export_fields`, defaulting to `list_display`.
    export_fields: tuple[str, ...] = ()
    #: `ModelAdmin.uploads` (ADR-0023): file and image fields by name.
    uploads: Mapping[str, Upload] = dataclasses.field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class RelatedPanel:
    """One `ModelAdmin.related` entry: a one-to-many relationship (ADR-0021)."""

    name: str
    #: The child class; the panel exists while exactly this class is registered.
    child_model: type[Any]
    #: The child's attribute holding the parent's key (its foreign key column).
    fk_field: str


class Registry:
    """Registered models keyed by identity, in registration order."""

    def __init__(self) -> None:
        """Create an empty registry."""
        self._by_identity: dict[str, RegisteredModel] = {}

    def add(self, registered: RegisteredModel) -> None:
        """Store ``registered``; reject duplicate identities and models."""
        label = registered.admin_class.__name__
        if registered.identity in self._by_identity:
            msg = (
                f"{label}: identity {registered.identity!r} is already registered; "
                "set a different identity."
            )
            raise ConfigurationError(msg)
        for existing in self._by_identity.values():
            if existing.model is registered.model:
                msg = (
                    f"{label}: model {registered.model.__name__} is already registered "
                    f"by {existing.admin_class.__name__}."
                )
                raise ConfigurationError(msg)
        everything = [*self._by_identity.values(), registered]
        for parent in everything:
            for panel in parent.related.values():
                child = next((c for c in everything if c.model is panel.child_model), None)
                if child is not None and (parent is registered or child is registered):
                    _check_child(parent, panel, child)
        self._by_identity[registered.identity] = registered

    def related_child(self, panel: RelatedPanel) -> RegisteredModel | None:
        """Return the registration of a panel's child model (its exact class), if any."""
        return next((c for c in self if c.model is panel.child_model), None)

    def get(self, identity: str) -> RegisteredModel:
        """Return the model registered under ``identity`` or raise ``KeyError``."""
        return self._by_identity[identity]

    def for_admin_class(self, admin_class: type[Any]) -> RegisteredModel:
        """Return the registration of a ModelAdmin class.

        Raises:
            ConfigurationError: if the class is not registered.

        """
        for registered in self:
            if registered.admin_class is admin_class:
                return registered
        msg = f"{admin_class.__name__} is not registered with this Admin."
        raise ConfigurationError(msg)

    def codenames(self) -> list[str]:
        """Every permission codename of the registered models, in registration order."""
        return [
            f"{registered.identity}.{key}"
            for registered in self
            for key in (*ACTIONS, *registered.extra_permissions)
        ]

    def target_of(self, target: Column[Any]) -> RegisteredModel | None:
        """Return the registered model whose primary key is `target`.

        Several models can share the column (single-table inheritance): the
        model that owns the table is preferred, then registration order.
        Models with a composite key are never targets (ADR-0020 §8): an FK to
        one of their key columns stays a plain value.
        """
        candidates = [c for c in self if len(c.pk_fields) == 1 and c.fields[c.pk_field] is target]
        if not candidates:
            return None
        owners = [c for c in candidates if not sa_inspect(c.model).single]
        return (owners or candidates)[0]

    def __iter__(self) -> Iterator[RegisteredModel]:
        """Iterate in registration order."""
        return iter(self._by_identity.values())

    def __len__(self) -> int:
        """Return the number of registered models."""
        return len(self._by_identity)


def _check_child(parent: RegisteredModel, panel: RelatedPanel, child: RegisteredModel) -> None:
    """Refuse a panel whose child admin could not create children for the parent."""
    spec = child.field_specs.get(panel.fk_field)
    if spec is None or spec.readonly:
        state = "excluded" if spec is None else "read-only"
        msg = (
            f"{parent.admin_class.__name__}: related: {panel.name!r} needs the foreign key "
            f"{panel.fk_field!r} of {child.admin_class.__name__}, which is {state} there; "
            "children could not be created for a parent (ADR-0021)."
        )
        raise ConfigurationError(msg)


class _Validator:
    """Resolves one ModelAdmin subclass; every error names the class and option."""

    def __init__(
        self,
        admin_class: type[ModelAdmin],
        mapper: Mapper[Any],
        max_page_size: int,
        adapters: Sequence[FieldAdapter] = (),
        *,
        locales: Sequence[str] = ("en",),
        default_locale: str = "en",
        dialect_of: _DialectLookup | None = None,
    ) -> None:
        self.cls = admin_class
        self.dialect_of = dialect_of
        #: The model's dialect name, looked up once and only if a field needs it.
        self.dialect_name: str | None = None
        self.dialect_looked_up = False
        self.adapters = tuple(adapters)
        self.locales = tuple(locales)
        self.default_locale = default_locale
        self.label = admin_class.__name__
        self.mapper = mapper
        self.max_page_size = max_page_size
        self.available: Mapping[str, Column[Any]] = mapped_columns(mapper)
        self.managed: frozenset[int] = _managed_column_ids(mapper)
        self.excluded: frozenset[str] = frozenset()  # set once `exclude` is validated
        self.relationships: frozenset[str] = frozenset(mapper.relationships.keys())
        self.m2m_names: tuple[str, ...] = ()  # set once `many_to_many` is validated
        #: Values of deprecated options set on the class, by their new name (ADR-0029 §2).
        self.renamed: Mapping[str, object] = {}

    def fail(self, message: str) -> ConfigurationError:
        return ConfigurationError(f"{self.label}: {message}")

    def option(self, option: str) -> object:
        """Return an option's value: a deprecated option's under its new name, or the class's."""
        if option in self.renamed:
            return self.renamed[option]
        value: object = getattr(self.cls, option)
        return value

    # ------------------------------------------------------------------ entry
    def resolve(self) -> RegisteredModel:
        self._check_hooks()
        self.renamed = renamed_options(self.cls, ModelAdmin)  # warns once per registration
        self._check_attributes()
        pk_fields = self._pk_fields()
        pk_field = pk_fields[0]

        exclude = self._fields("exclude")
        self._check_keys_kept(pk_fields, exclude)
        self.excluded = frozenset(exclude)
        visible = self._visible_fields()
        links = self._many_to_many()
        self.m2m_names = tuple(links)
        limits = self._many_to_many_limits()

        list_display = self._fields("list_display", visible_only=True) or self._default_list(
            pk_fields, visible
        )
        adapted = {
            key: found
            for key, column in visible.items()
            if (found := self._adapter(column)) is not None
        }  # the same function the field specs use: one source of truth
        search_fields = self._fields("search_fields", visible_only=True)
        for field in search_fields:
            if field in adapted:
                if "search" not in adapted[field].supports:
                    raise self.fail(
                        f"search_fields: {field!r} uses a field adapter that does not "
                        "support search (FieldAdapter.supports)."
                    )
            elif not is_text(visible[field]):
                raise self.fail(
                    f"search_fields: {field!r} is not a string/text column; "
                    "only text columns can be searched."
                )
        list_filter = self._fields("list_filter", visible_only=True)
        for field in list_filter:
            if field in adapted and "filter" not in adapted[field].supports:
                raise self.fail(
                    f"list_filter: {field!r} uses a field adapter that does not "
                    "support filters (FieldAdapter.supports)."
                )
        self._warn_sensitive(visible)
        readonly_entries = self._fields("readonly_fields", visible_only=True, allow_m2m=True)
        readonly_fields = frozenset(f for f in readonly_entries if f not in links)
        self._check_readonly_aliases(readonly_fields, visible)
        column_labels = self._column_labels()
        help_texts = self._help_texts()
        many_to_many = {
            name: ManyToManyField(
                name=name,
                label=column_labels.get(name) or humanize(name),
                readonly=name in readonly_entries or link.viewonly,
                max_items=limits.get(name, DEFAULT_MAX_RELATED_ITEMS),
                link=link,
                help_text=help_texts.get(name),
            )
            for name, link in links.items()
        }
        field_specs = {
            key: self._field_spec(key, column, column_labels.get(key), key in readonly_fields)
            for key, column in visible.items()
        }
        field_specs = {  # an entry replaces the column comment
            key: spec
            if (text := help_texts.get(key)) is None
            else dataclasses.replace(spec, help_text=text)
            for key, spec in field_specs.items()
        }
        field_specs = self._with_widgets(field_specs)
        field_specs = self._choice_labels(field_specs, adapted)
        can_create = self._flag("can_create")
        can_export = self._flag("can_export")
        if can_create:
            self._warn_create_blocked(field_specs)

        name = self._name()
        identity = self._identity()
        ordering = self._ordering()
        for field, _descending in ordering:
            found = adapted.get(field)
            if found is not None and "order" not in found.supports:
                raise self.fail(
                    f"ordering: {field!r} uses a field adapter that does not support "
                    "ordering (FieldAdapter.supports)."
                )
        uploads = self._uploads(visible, adapted, search_fields, ordering)
        field_specs = {
            key: (
                dataclasses.replace(
                    spec,
                    type=upload.kind,
                    upload=upload,
                    max_length=None,
                    default=None,
                    widget=None,
                )
                if (upload := uploads.get(key)) is not None
                else spec
            )
            for key, spec in field_specs.items()
        }
        self._check_list_filter(list_filter, field_specs)
        writable_many = [
            ManyKeys(
                name=field.name,
                key_spec=self._target_key_spec(field.link),
                max_items=field.max_items,
            )
            for field in many_to_many.values()
            if not field.readonly
        ]
        create_schema, update_schema = build_write_schemas(self.label, field_specs, writable_many)
        return RegisteredModel(
            admin_class=self.cls,
            model=self.mapper.class_,
            identity=identity,
            name=name,
            name_plural=self._name_plural(name),
            icon=self._icon(),
            pk_field=pk_field,
            pk_fields=pk_fields,
            fields=MappingProxyType(visible),
            field_specs=MappingProxyType(field_specs),
            list_display=tuple(list_display),
            search_fields=tuple(search_fields),
            list_filter=tuple(list_filter),
            ordering=ordering,
            sortable_fields=_sortable(list_display, ordering, field_specs),
            readonly_fields=readonly_fields,
            exclude=self.excluded,
            column_labels=column_labels,
            many_to_many=MappingProxyType(many_to_many),
            page_size=self._page_size(),
            extra_permissions=(extra := self._extra_permissions(identity, can_export)),
            actions=self._actions(extra),
            audit_redact=self._audit_redact(visible, many_to_many),
            related=MappingProxyType(self._related(pk_fields)),
            can_create=can_create,
            can_edit=self._flag("can_edit"),
            can_delete=self._flag("can_delete"),
            can_export=can_export,
            export_fields=self._export_fields(list_display),
            uploads=MappingProxyType(uploads),
            create_schema=create_schema,
            update_schema=update_schema,
        )

    def _actions(self, extra_permissions: Mapping[str, str]) -> Mapping[str, ResolvedAction]:
        value: object = self.option("actions")
        if isinstance(value, str) or not isinstance(value, Sequence):
            raise self.fail("actions must be a list or tuple of @action functions.")
        resolved: dict[str, ResolvedAction] = {}
        allowed = {"edit", "delete", *extra_permissions}
        for entry in value:
            if entry == DELETE_SELECTED:
                found = DELETE_SELECTED_ACTION
            else:
                spec = spec_of(entry)
                if spec is None:
                    raise self.fail(
                        f"actions: {entry!r} must be decorated with "
                        f"@faststudio.actions.action, or be {DELETE_SELECTED!r}."
                    )
                if spec.permission not in allowed:
                    raise self.fail(
                        f"actions: {getattr(entry, '__name__', entry)!r} needs permission "
                        f"{spec.permission!r}, which is neither 'edit', 'delete' nor a key "
                        "of extra_permissions."
                    )
                found = ResolvedAction(
                    name=entry.__name__,
                    label=self._resolved(f"actions: {entry.__name__!r} label", spec.label),
                    permission=spec.permission,
                    confirm=None
                    if spec.confirm is None
                    else self._resolved(f"actions: {entry.__name__!r} confirm", spec.confirm),
                    destructive=spec.destructive,
                    placement=spec.placement,
                    function=entry,
                )
            if found.name in resolved:
                raise self.fail(f"actions: {found.name!r} is listed twice.")
            resolved[found.name] = found
        return MappingProxyType(resolved)

    # ------------------------------------------------------------------ model
    def _check_keys_kept(self, pk_fields: tuple[str, ...], exclude: list[str]) -> None:
        for key in pk_fields:
            if key in exclude:
                raise self.fail(f"exclude: the primary key {key!r} cannot be excluded.")

    def _pk_fields(self) -> tuple[str, ...]:
        """Primary-key attributes in the mapper's key order (composite keys: ADR-0020)."""
        keys: list[str] = []
        for column in self.mapper.primary_key:
            key = self.mapper.get_property_by_column(column).key
            if key not in self.available:
                raise self.fail(  # pragma: no cover - defensive; mapped_columns keeps pk columns
                    f"primary key attribute {key!r} could not be resolved to a column."
                )
            keys.append(key)
        return tuple(keys)

    def _visible_fields(self) -> dict[str, Column[Any]]:
        """Non-excluded fields; reject attributes aliasing an excluded column."""
        excluded_columns = {id(self.available[name]): name for name in self.excluded}
        visible: dict[str, Column[Any]] = {}
        for key, column in self.available.items():
            if key in self.excluded:
                continue
            original = excluded_columns.get(id(column))
            if original is not None:
                raise self.fail(
                    f"exclude: attribute {key!r} maps to the same column as excluded field "
                    f"{original!r}; exclude it too."
                )
            visible[key] = column
        return visible

    def _siblings(self, key: str, column: Column[Any]) -> list[Column[Any]]:
        """Other columns of the same attribute (joined-inheritance primary keys)."""
        prop = self.mapper.get_property(key)
        others = [
            canonical_column(c) for c in getattr(prop, "columns", ()) if isinstance(c, Column)
        ]
        return [c for c in others if c is not column]

    def _is_managed(self, column: Column[Any], siblings: Sequence[Column[Any]]) -> bool:
        return any(id(c) in self.managed for c in (column, *siblings))

    def _field_spec(
        self, key: str, column: Column[Any], label: str | None, readonly: bool
    ) -> FieldSpec:
        siblings = self._siblings(key, column)
        try:
            return build_field_spec(
                key,
                column,
                label=label,
                readonly=readonly,
                siblings=siblings,
                managed=self._is_managed(column, siblings),
                adapters=self._adapters_for(column),
                primary_key=self._is_key(column),
                dialect=self._dialect,
            )
        except NoReferenceError as exc:
            raise self.fail(
                f"field {key!r} has a foreign key that cannot be resolved: {exc}"
            ) from exc
        except ConfigurationError as exc:  # a failing FieldAdapter.accepts
            raise self.fail(str(exc)) from exc

    def _dialect(self) -> str | None:
        """Return the dialect name of the model's engine, None if unknown (#179).

        Looked up on the first unconstrained `Numeric`, whose stored precision
        depends on it. Unknown, such a column is checked as unconstrained: one
        warning, since MySQL and MariaDB would round what does not fit.
        """
        if not self.dialect_looked_up:
            self.dialect_looked_up = True
            name = None if self.dialect_of is None else self.dialect_of(self.mapper)
            self.dialect_name = name
            if name is None and self.dialect_of is not None:
                logger.warning(
                    "%s: cannot tell which database %s is stored in (no bind for it, "
                    "or get_bind() failed, at register()), so a Numeric column without a "
                    "precision is checked as unconstrained. MySQL and MariaDB store it as "
                    "DECIMAL(10,0) and round what does not fit: there, declare "
                    "Numeric(precision, scale), or bind the session maker.",
                    self.label,
                    self.mapper.class_.__name__,
                )
        return self.dialect_name

    def _warn_create_blocked(self, field_specs: Mapping[str, FieldSpec]) -> None:
        """Warn if the database needs a value that no create request can supply."""
        blocked: list[str] = []
        for key, column in self.available.items():
            siblings = self._siblings(key, column)
            if not is_required_column(column, siblings, managed=self._is_managed(column, siblings)):
                continue
            spec = field_specs.get(key)
            if spec is None or spec.readonly:
                blocked.append(key)
        if blocked:
            logger.warning(
                "%s: creating rows will fail because required field(s) %s are excluded or "
                "readonly; set can_create = False or give them a default.",
                self.label,
                ", ".join(repr(k) for k in blocked),
            )

    def _check_list_filter(
        self, list_filter: Sequence[str], field_specs: Mapping[str, FieldSpec]
    ) -> None:
        """Refuse a `list_filter` field no filter kind covers (ADR-0032 §1)."""
        for field in list_filter:
            spec = field_specs[field]
            kind = filter_kind(spec)
            relation = spec.relation if kind == "relation" else None
            if relation is not None and relation.value_type == "float":
                logger.warning(
                    "%s: list_filter %r is a foreign key of float type; no float key "
                    "can be parsed, so the filter accepts only 'null' (see "
                    'docs/configuration.md, "Other foreign keys").',
                    self.label,
                    field,
                )
            if kind is not None:
                continue
            if is_composite_key_part(spec):
                raise self.fail(
                    f"list_filter: {field!r} is part of a composite foreign key, which "
                    "cannot be a filter (ADR-0020)."
                )
            raise self.fail(
                f"list_filter: {field!r} must be a boolean or enum column, a foreign key "
                "to a single-column primary key, or a date, datetime or number column; "
                f"it is {spec.type!r}."
            )

    def _check_readonly_aliases(
        self, readonly_fields: frozenset[str], visible: Mapping[str, Column[Any]]
    ) -> None:
        """Reject attributes that would keep a readonly column writable."""
        readonly_columns = {id(visible[name]): name for name in readonly_fields}
        writable_columns: dict[int, str] = {}
        for key, column in visible.items():
            original = readonly_columns.get(id(column))
            if original is not None and key not in readonly_fields:
                raise self.fail(
                    f"readonly_fields: attribute {key!r} maps to the same column as readonly "
                    f"field {original!r}; add it to readonly_fields (or exclude it)."
                )
            if key in readonly_fields:
                continue
            other = writable_columns.setdefault(id(column), key)
            if other != key:
                raise self.fail(
                    f"attributes {other!r} and {key!r} map to the same column; make one of "
                    "them readonly or exclude it so a request cannot send both."
                )

    def _warn_sensitive(self, visible: Mapping[str, Column[Any]]) -> None:
        exposed = [key for key in visible if looks_sensitive(key)]
        if exposed:
            logger.warning(
                "%s: field(s) %s look sensitive but are not excluded; add them to "
                "`exclude` unless they are safe to show and edit.",
                self.label,
                ", ".join(repr(k) for k in exposed),
            )

    # ------------------------------------------------------------------ options
    def _check_hooks(self) -> None:
        for hook in PERMISSION_HOOKS:
            bound: object = getattr(self.cls, hook)
            if not (
                inspect.ismethod(bound)
                and bound.__self__ is self.cls
                and inspect.iscoroutinefunction(bound)
            ):
                returns = "ColumnElement[bool] | None" if hook == "visible_rows" else "bool"
                raise self.fail(
                    f"{hook} must be an async classmethod: "
                    f"`@classmethod async def {hook}(cls, request, ...) -> {returns}`."
                )

    def _audit_redact(
        self, visible: Mapping[str, object], many_to_many: Mapping[str, object]
    ) -> frozenset[str]:
        value: object = self.option("audit_redact")
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise self.fail("audit_redact must be a list or tuple of field names.")
        for name in value:
            if not isinstance(name, str) or (name not in visible and name not in many_to_many):
                raise self.fail(
                    f"audit_redact: {name!r} is not a field of the admin (excluded fields "
                    "are never recorded)."
                )
        return frozenset(value)

    def _export_fields(self, list_display: Sequence[str]) -> tuple[str, ...]:
        """Resolve `export_fields` (ADR-0022 §1): columns only, never excluded ones."""
        if self.option("export_fields") is None:
            return tuple(list_display)
        fields = self._fields("export_fields", visible_only=True)
        if not fields:
            raise self.fail("export_fields must name at least one field (or be None).")
        return tuple(fields)

    def _extra_permissions(self, identity: str, can_export: bool) -> Mapping[str, str]:
        value: object = self.option("extra_permissions")
        if not isinstance(value, Mapping):
            raise self.fail("extra_permissions must be a mapping of key to description.")
        result: dict[str, str] = {}
        declared = dict(value)
        if can_export:  # ADR-0022 §2: a host's own label for it is kept
            declared.setdefault(
                # English, like the built-in descriptions: stored rows must not follow a locale.
                EXPORT_PERMISSION,
                f"Can export {english_text(self._name_plural(self._name())).lower()}",
            )
        for key, description in declared.items():
            if not isinstance(key, str) or not _PERMISSION_KEY.fullmatch(key):
                raise self.fail(f"extra_permissions: {key!r} must match [a-z][a-z0-9_]{{0,40}}.")
            if key in ACTIONS:
                raise self.fail(
                    f"extra_permissions: {key!r} is one of the built-in actions {ACTIONS}."
                )
            if len(f"{identity}.{key}") > MAX_CODENAME_LENGTH:
                raise self.fail(
                    f"extra_permissions: the codename {identity}.{key} is longer than "
                    f"{MAX_CODENAME_LENGTH} characters."
                )
            if not isinstance(description, str):
                raise self.fail(f"extra_permissions[{key!r}] must be a description (str).")
            result[key] = description
        return MappingProxyType(result)

    def _check_attributes(self) -> None:
        """Refuse unknown options, then warn about public helpers (once per registration)."""
        self._check_unknown_options()
        self._warn_public_helpers()

    def _check_unknown_options(self) -> None:
        known = sorted(OPTION_NAMES)
        for klass in self.cls.__mro__:
            if klass in (ModelAdmin, object):
                continue
            for attr, value in vars(klass).items():
                if attr.startswith("_") or attr in OPTION_NAMES or is_deprecated_option(attr):
                    continue
                if callable(value) or isinstance(value, (classmethod, staticmethod, property)):
                    continue
                self._reject_unknown(attr, known)

    def _warn_public_helpers(self) -> None:
        """Log one warning per public helper of the class (ADR-0030, maintainer decision 4).

        FastStudio may add public `ModelAdmin` hooks in a 1.x minor (ADR-0029
        §1.1), so a public callable, classmethod, staticmethod, property or
        nested class on the subclass, or on a class between it and
        `ModelAdmin` in the MRO, could collide with one. Hooks, options and
        names starting with ``_`` (dunders included) are exempt. A log record,
        not `warnings.warn`: it is advice to the host, emitted once per call.
        """
        mro = self.cls.__mro__
        seen: set[str] = set()
        for klass in mro[: mro.index(ModelAdmin)]:
            for attr, value in vars(klass).items():
                if attr in seen or attr.startswith("_") or attr in _NOT_HELPERS:
                    continue
                seen.add(attr)
                kind = _helper_kind(value)
                if kind is None or is_deprecated_option(attr):
                    continue
                logger.warning(
                    "%s: %r is a public %s defined on %s; FastStudio may add a ModelAdmin "
                    "hook of that name in a 1.x release (ADR-0029 §1.1), so start it with "
                    "'_' (rename it to %r).",
                    self.label,
                    attr,
                    kind,
                    klass.__name__,
                    f"_{attr}",
                )

    def _reject_unknown(self, attr: str, known: list[str]) -> None:
        if attr in _UNSUPPORTED_OPTIONS:
            raise self.fail(f"option {attr!r} is not supported: {_UNSUPPORTED_OPTIONS[attr]}.")
        if attr in _OPTION_ALIASES:
            raise self.fail(f"unknown option {attr!r}; did you mean {_OPTION_ALIASES[attr]!r}?")
        hint = next(iter(difflib.get_close_matches(attr, known, n=1, cutoff=0.8)), None)
        suggestion = f" Did you mean {hint!r}?" if hint else ""
        raise self.fail(
            f"unknown option {attr!r}.{suggestion} Custom class attributes must start "
            "with '_' so misspelled options never fail silently."
        )

    def _overridden(self, option: str) -> bool:
        return option in self.renamed or any(
            option in vars(klass) for klass in self.cls.__mro__ if klass not in (ModelAdmin, object)
        )

    def _sequence(self, option: str) -> Sequence[object]:
        value: object = self.option(option)
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise self.fail(f"{option} must be a list or tuple of field names.")
        return value

    def _field_name(self, option: str, entry: object, *, allow_m2m: bool = False) -> str:
        if not isinstance(entry, str):
            raise self.fail(f"{option}: entries must be field names (str), got {entry!r}.")
        if entry in self.m2m_names:
            if allow_m2m:
                return entry
            # `exclude` is validated before `many_to_many`; it gets the relationship message.
            raise self.fail(
                f"{option}: {entry!r} is a many-to-many field; many-to-many fields cannot be "
                "listed, searched, filtered or sorted in this version."
            )
        if entry not in self.available and entry in self.relationships:
            if option == "exclude":
                raise self.fail(
                    f"exclude: {entry!r} is a relationship, not a column; leave it out of "
                    "many_to_many to keep it hidden."
                )
            raise self.fail(
                f"{option}: {entry!r} is a relationship, not a column. Plain many-to-many "
                "relationships can be shown by listing them in many_to_many."
            )
        if entry not in self.available:
            raise self.fail(
                f"{option}: unknown field {entry!r}. Available fields: {', '.join(self.available)}."
            )
        return entry

    def _fields(
        self, option: str, *, visible_only: bool = False, allow_m2m: bool = False
    ) -> list[str]:
        result: list[str] = []
        for entry in self._sequence(option):
            field = self._field_name(option, entry, allow_m2m=allow_m2m)
            if field in result:
                raise self.fail(f"{option}: duplicate field {field!r}.")
            if visible_only and field in self.excluded:
                raise self.fail(f"{option}: {field!r} is excluded and cannot be used here.")
            result.append(field)
        return result

    def _many_to_many(self) -> dict[str, ManyToManyLink]:
        """Resolve `many_to_many` to plain many-to-many links (ADR-0010)."""
        links: dict[str, ManyToManyLink] = {}
        for entry in self._sequence("many_to_many"):
            if not isinstance(entry, str):
                raise self.fail(
                    f"many_to_many: entries must be relationship names (str), got {entry!r}."
                )
            if entry in links:
                raise self.fail(f"many_to_many: duplicate field {entry!r}.")
            if entry in self.available:
                raise self.fail(f"many_to_many: {entry!r} is a column, not a relationship.")
            if entry not in self.relationships:
                raise self.fail(
                    f"many_to_many: unknown relationship {entry!r}. Available many-to-many "
                    f"relationships: {', '.join(self._plain_relationships()) or 'none'}."
                )
            try:
                link = plain_many_to_many(self.mapper.relationships[entry])
            except NotPlainError as exc:
                raise self.fail(
                    f"many_to_many: {entry!r} is not a plain many-to-many relationship: "
                    f"{exc.reason}."
                ) from None
            if not link.unique_pair:
                logger.warning(
                    "%s: association table %r has no primary key or unique constraint on "
                    "(%s, %s); add one so concurrent writes cannot store duplicate links.",
                    self.label,
                    link.secondary.name,
                    link.local_fk.name,
                    link.remote_fk.name,
                )
            links[entry] = link
        return links

    def _related(self, pk_fields: tuple[str, ...]) -> dict[str, RelatedPanel]:
        """Resolve `related` to one-to-many panels (ADR-0021 §1)."""
        value: object = self.option("related")
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise self.fail("related must be a list or tuple of relationship names.")
        panels: dict[str, RelatedPanel] = {}
        for entry in value:
            if not isinstance(entry, str):
                raise self.fail(
                    f"related: entries must be relationship names (str), got {entry!r}."
                )
            if entry in panels:
                raise self.fail(f"related: duplicate relationship {entry!r}.")
            if entry in self.available:
                raise self.fail(f"related: {entry!r} is a column, not a relationship.")
            if entry not in self.relationships:
                one_to_many = [
                    name
                    for name, rel in self.mapper.relationships.items()
                    if rel.direction is RelationshipDirection.ONETOMANY and rel.secondary is None
                ]
                raise self.fail(
                    f"related: unknown relationship {entry!r}. One-to-many relationships: "
                    f"{', '.join(one_to_many) or 'none'}."
                )
            panels[entry] = self._panel(entry, pk_fields)
        return panels

    def _panel(self, name: str, pk_fields: tuple[str, ...]) -> RelatedPanel:
        relationship = self.mapper.relationships[name]
        if relationship.secondary is not None:
            raise self.fail(
                f"related: {name!r} is a many-to-many relationship; list it in many_to_many, "
                "or map the association table as a model and use its relationship."
            )
        if relationship.direction is not RelationshipDirection.ONETOMANY:
            raise self.fail(f"related: {name!r} must be a one-to-many relationship.")
        if len(pk_fields) != 1:
            raise self.fail(
                f"related: {name!r}: models with a composite primary key cannot have related "
                "panels in this version (ADR-0021)."
            )
        pairs = relationship.local_remote_pairs or []
        if len(pairs) == 1:
            local, remote = pairs[0]
            if (
                isinstance(local, Column)
                and isinstance(remote, Column)
                and self._is_key_attribute(local, pk_fields[0])
                and self._reaches_key(local)
                and references(remote, local)
                and is_equality(relationship.primaryjoin, local, remote)
            ):
                try:
                    fk_field = relationship.mapper.get_property_by_column(remote).key
                except UnmappedColumnError:
                    pass  # the child maps no attribute for its foreign key
                else:
                    return RelatedPanel(
                        name=name, child_model=relationship.mapper.class_, fk_field=fk_field
                    )
        raise self.fail(
            f"related: {name!r} must join one foreign key column of the child to this "
            "model's primary key, with no other join condition (ADR-0021)."
        )

    def _is_key_attribute(self, column: Column[Any], pk_field: str) -> bool:
        """Whether `column` is mapped by the key attribute (any table of an inheritance chain)."""
        try:
            return self.mapper.get_property_by_column(column).key == pk_field
        except UnmappedColumnError:
            return False

    def _reaches_key(self, column: Column[Any]) -> bool:
        """Whether `column` holds the key's value (the key, or a key-to-key FK chain to it).

        That is the key column itself, or a key column of a joined subclass table.
        Mapping several columns under the key attribute (`column_property`, a custom
        `inherit_condition`) does not make them equal, so that alone is not enough. A
        compound `inherit_condition` (`and_(...)`) is refused too.
        """
        target = self.mapper.primary_key[0]
        joins = [
            mapper.inherit_condition
            for mapper in self.mapper.iterate_to_root()
            if mapper.inherit_condition is not None
        ]
        current, seen = column, set[int]()
        while current is not target:
            if id(current) in seen or not current.primary_key:
                return False
            seen.add(id(current))
            # Each step is the join the inheritance uses, not just any foreign key.
            following = [
                fk.column
                for fk in current.foreign_keys
                if fk.column.primary_key
                and fk.column.table in self.mapper.tables
                and any(is_equality(join, current, fk.column) for join in joins)
            ]
            if len(following) != 1:
                return False
            current = following[0]
        return True

    @staticmethod
    def _target_key_spec(link: ManyToManyLink) -> FieldSpec:
        """Describe the target primary key, so each sent key is validated like it."""
        # No dialect (#179): `_many._KEY_TYPES` refuses decimal target keys at register().
        return build_field_spec(
            "key",
            link.target_pk,
            label=None,
            readonly=False,
            siblings=[],
            managed=False,
            primary_key=True,  # the target mapper's only key column (introspection/_many.py)
        )

    def _plain_relationships(self) -> list[str]:
        names: list[str] = []
        for name, relationship in self.mapper.relationships.items():
            try:
                plain_many_to_many(relationship)
            except NotPlainError:
                continue
            names.append(name)
        return names

    def _many_to_many_limits(self) -> dict[str, int]:
        limits: object = self.option("many_to_many_limits")
        if not isinstance(limits, Mapping):
            raise self.fail("many_to_many_limits must be a mapping of field name to int.")
        result: dict[str, int] = {}
        for key, value in limits.items():
            if key not in self.m2m_names:
                raise self.fail(f"many_to_many_limits: {key!r} is not listed in many_to_many.")
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or not 1 <= value <= MAX_RELATED_ITEMS_LIMIT
            ):
                raise self.fail(
                    f"many_to_many_limits[{key!r}] must be an int between 1 and "
                    f"{MAX_RELATED_ITEMS_LIMIT}."
                )
            result[key] = value
        return result

    def _default_list(
        self, pk_fields: tuple[str, ...], visible: Mapping[str, Column[Any]]
    ) -> list[str]:
        others = [key for key in visible if key not in pk_fields]
        return [*pk_fields, *others[:_DEFAULT_LIST_COLUMNS]]

    def _adapter(self, column: Column[Any]) -> FieldAdapter | None:
        """Return the column's adapter; `accepts` errors name this admin class."""
        try:
            return matching_adapter(column, self._adapters_for(column))
        except ConfigurationError as exc:
            raise self.fail(str(exc)) from exc

    def _adapters_for(self, column: Column[Any]) -> tuple[FieldAdapter, ...]:
        """Adapters for `column`: none for the mapper's key columns (ADR-0019 §3).

        The mapper may declare a primary key the table does not flag
        (`__mapper_args__["primary_key"]`), so the column's own flag is not enough.
        """
        if self._is_key(column):
            return ()
        return self.adapters

    def _uploads(
        self,
        visible: Mapping[str, Column[Any]],
        adapted: Mapping[str, FieldAdapter],
        search_fields: Sequence[str],
        ordering: Sequence[tuple[str, bool]],
    ) -> dict[str, Upload]:
        """Resolve `ModelAdmin.uploads` (ADR-0023 §1): string columns holding keys."""
        value: object = self.option("uploads")
        if not isinstance(value, Mapping):
            raise self.fail("uploads must be a mapping of field name to faststudio.storage.Upload.")
        widgets: object = self.option("widgets")
        with_widget = set(widgets) if isinstance(widgets, Mapping) else set()
        result: dict[str, Upload] = {}
        for name, upload in value.items():
            if not isinstance(name, str) or name not in visible:
                raise self.fail(f"uploads: {name!r} is not a visible column field.")
            if not isinstance(upload, Upload):
                raise self.fail(
                    f"uploads: {name!r} must be a faststudio.storage.Upload, "
                    f"got {type(upload).__name__}."
                )
            column = visible[name]
            if self._is_key(column):
                raise self.fail(f"uploads: {name!r} is a primary key column.")
            if column.foreign_keys:
                raise self.fail(f"uploads: {name!r} is a foreign key column.")
            if name in adapted:
                raise self.fail(
                    f"uploads: {name!r} uses a field adapter; upload fields hold FastStudio's keys."
                )
            if value_type(column) not in {"string", "text"}:
                raise self.fail(f"uploads: {name!r} must be a string or text column.")
            length = getattr(base_type(column.type), "length", None)
            if isinstance(length, int) and length < MAX_KEY_LENGTH:
                raise self.fail(
                    f"uploads: {name!r} must be String({MAX_KEY_LENGTH}) or longer (or Text) "
                    "to hold an upload key."
                )
            if name in with_widget:
                raise self.fail(f"uploads: {name!r} cannot have a widget (ModelAdmin.widgets).")
            if name in search_fields:
                raise self.fail(f"uploads: {name!r} cannot be in search_fields.")
            if any(field == name for field, _ in ordering):
                raise self.fail(f"uploads: {name!r} cannot be in ordering.")
            result[name] = upload
        return result

    def _is_key(self, column: Column[Any]) -> bool:
        """Whether `column` is one of the mapper's key columns, flagged or not."""
        return any(column is key for key in self.mapper.primary_key)

    def _with_widgets(self, specs: dict[str, FieldSpec]) -> dict[str, FieldSpec]:
        """Apply `ModelAdmin.widgets`, each checked against its field's type (ADR-0019 §9)."""
        value: object = self.option("widgets")
        if not isinstance(value, Mapping):
            raise self.fail("widgets must be a mapping of field name to widget.")
        result = dict(specs)
        for name, widget in value.items():
            if not isinstance(name, str) or name not in specs:
                raise self.fail(f"widgets: {name!r} is not a visible column field.")
            if not isinstance(widget, str) or widget not in WIDGET_TYPES:
                raise self.fail(f"widgets: {widget!r} is not one of {sorted(WIDGET_TYPES)}.")
            spec = specs[name]
            if spec.type not in WIDGET_TYPES[widget]:
                allowed = ", ".join(sorted(WIDGET_TYPES[widget]))
                raise self.fail(
                    f"widgets: {widget!r} needs a field of type {allowed}; "
                    f"{name!r} is {spec.type!r}."
                )
            result[name] = dataclasses.replace(spec, widget=widget)
        return result

    def _ordering(self) -> tuple[tuple[str, bool], ...]:
        result: list[tuple[str, bool]] = []
        seen: set[str] = set()
        for entry in self._sequence("ordering"):
            if not isinstance(entry, str) or not entry:
                raise self.fail(f"ordering: invalid entry {entry!r}; use 'field' or '-field'.")
            descending = entry.startswith("-")
            field = self._field_name("ordering", entry[1:] if descending else entry)
            if field in self.excluded:
                raise self.fail(f"ordering: {field!r} is excluded and cannot be used here.")
            if field in seen:
                raise self.fail(f"ordering: duplicate field {field!r}.")
            seen.add(field)
            result.append((field, descending))
        return tuple(result)

    def _identity(self) -> str:
        value: object = self.option("identity")
        if value is None:
            value = getattr(self.mapper.local_table, "name", None)
        if not isinstance(value, str) or not _IDENTITY.fullmatch(value):
            raise self.fail(
                f"identity {value!r} is invalid: use 1-64 lowercase letters, digits, '_' or '-' "
                "(set `identity = ...` explicitly if the table name does not fit)."
            )
        return value

    def _text(self, option: str, value: object) -> str:
        return self._checked_text(option, value, _MAX_NAME_LENGTH)

    def _long_text(self, option: str, value: object) -> str:
        return self._checked_text(option, value, _MAX_HELP_TEXT_LENGTH)

    def _checked_text(self, option: str, value: object, max_length: int) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > max_length:
            raise self.fail(f"{option} must be a non-empty str of at most {max_length} chars.")
        # Cs: a lone surrogate cannot be encoded as UTF-8, so /meta would fail.
        if any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in value):
            raise self.fail(
                f"{option} must not contain control or invisible formatting characters."
            )
        return value.strip()

    def _localized(self, option: str, value: object) -> str:
        """Check a `LocalizedText` option and resolve it for the admin's locales."""
        return self._resolved(option, check_localized(value, option, self._text, self.fail))

    def _resolved(self, option: str, value: str | Mapping[str, str]) -> str:
        """Resolve a shape-checked `LocalizedText`: a `str`, or a `Label` per locale."""
        require_fallback(value, option, self.default_locale, self.fail)
        return resolve_label(value, self.locales, self.default_locale)

    def _name(self) -> str:
        if self.option("name") is None:
            return _humanize(self.mapper.class_.__name__)
        return self._localized("name", self.option("name"))

    def _name_plural(self, name: str) -> str:
        if self.option("name_plural") is None:
            value: object = self.option("name")
            if isinstance(value, Mapping) and set(value) - {"en"}:
                raise self.fail(
                    "name_plural is required when name has texts for locales other than 'en' "
                    "(the default plural is English)."
                )
            return _pluralize(english_text(name))
        return self._localized("name_plural", self.option("name_plural"))

    def _icon(self) -> str | None:
        icon: object = self.option("icon")
        if icon is None:
            return None
        if not isinstance(icon, str) or len(icon) > _MAX_ICON_LENGTH or not _ICON.fullmatch(icon):
            raise self.fail(f"icon {icon!r} must be a lucide icon name such as 'users'.")
        return icon

    def _column_labels(self) -> Mapping[str, str]:
        labels: object = self.option("column_labels")
        if not isinstance(labels, Mapping):
            raise self.fail("column_labels must be a mapping of field name to label.")
        result: dict[str, str] = {}
        for key, label in labels.items():
            field = self._field_name("column_labels", key, allow_m2m=True)
            if field in self.excluded:
                raise self.fail(f"column_labels: {field!r} is excluded and cannot be used here.")
            result[field] = self._localized(f"column_labels[{field!r}]", label)
        return MappingProxyType(result)

    def _help_texts(self) -> Mapping[str, str]:
        """Resolve `help_texts`: fields as for `column_labels`, texts up to 500 chars."""
        texts: object = self.option("help_texts")
        if not isinstance(texts, Mapping):
            raise self.fail("help_texts must be a mapping of field name to help text.")
        result: dict[str, str] = {}
        for key, text in texts.items():
            field = self._field_name("help_texts", key, allow_m2m=True)
            if field in self.excluded:
                raise self.fail(f"help_texts: {field!r} is excluded and cannot be used here.")
            option = f"help_texts[{field!r}]"
            result[field] = self._resolved(
                option, check_localized(text, option, self._long_text, self.fail)
            )
        return MappingProxyType(result)

    def _choice_labels(
        self, specs: dict[str, FieldSpec], adapted: Mapping[str, FieldAdapter]
    ) -> dict[str, FieldSpec]:
        """Apply `ModelAdmin.choice_labels` to enum columns' choices (ADR-0033 §1).

        Only the labels change: each choice keeps its wire value.
        """
        value: object = self.option("choice_labels")
        if not isinstance(value, Mapping):
            raise self.fail(
                "choice_labels must be a mapping of field name to a mapping of choice to label."
            )
        result = dict(specs)
        for key, labels in value.items():
            field = self._field_name("choice_labels", key, allow_m2m=True)
            if field in self.excluded:
                raise self.fail(f"choice_labels: {field!r} is excluded and cannot be used here.")
            if field in adapted:
                raise self.fail(
                    f"choice_labels: {field!r} uses a field adapter; its labels come from "
                    "FieldAdapter.choices."
                )
            spec = specs.get(field)  # None: a many-to-many field
            if (
                spec is not None
                and spec.relation is not None
                and spec.relation.value_type == "enum"
            ):
                raise self.fail(
                    f"choice_labels: {field!r} is a foreign key; its values are keys of another "
                    "table, so it has no choices to label."
                )
            if spec is None or spec.type != "enum" or spec.choices is None:
                kind = "many_to_many" if spec is None else spec.type
                raise self.fail(f"choice_labels: {field!r} is not an enum column; it is {kind!r}.")
            option = f"choice_labels[{field!r}]"
            if not isinstance(labels, Mapping) or not labels:
                raise self.fail(
                    f"{option} must be a non-empty mapping of enum member or name to label."
                )
            wires = tuple(choice.value for choice in spec.choices)
            resolved: dict[str, str] = {}
            for choice, label in labels.items():
                wire = self._choice_wire(option, spec, wires, choice)
                if wire in resolved:
                    raise self.fail(
                        f"{option}: {wire!r} is given twice (as a member and as its name)."
                    )
                resolved[wire] = self._localized(f"{option}[{wire!r}]", label)
            result[field] = dataclasses.replace(
                spec,
                choices=tuple(
                    Choice(c.value, resolved.get(c.value, c.label)) for c in spec.choices
                ),
            )
        return result

    def _choice_wire(
        self, option: str, spec: FieldSpec, wires: tuple[str, ...], choice: object
    ) -> str:
        """Return the wire value a `choice_labels` key names: a member, its name, or a string."""
        type_ = base_type(spec.column.type)
        enum_class = type_.enum_class if isinstance(type_, Enum) else None
        if isinstance(choice, enum.Enum):  # before `str`: a StrEnum member is both
            shown = f"{type(choice).__name__}.{choice.name}"
            if enum_class is None:
                listed = ", ".join(repr(w) for w in wires)
                raise self.fail(
                    f"{option}: {shown} is not one of its choices; this enum is declared "
                    f"with strings: {listed}."
                )
            if not isinstance(choice, enum_class):
                raise self.fail(f"{option}: {shown} is not a member of {enum_class.__name__}.")
            return choice.name
        if not isinstance(choice, str):
            raise self.fail(f"{option}: keys must be enum members or str, got {choice!r}.")
        if choice in wires:
            return choice
        if enum_class is not None:
            for member in enum_class:
                if member.value == choice:
                    raise self.fail(
                        f"{option}: {choice!r} is the value of {enum_class.__name__}."
                        f"{member.name}; use the member or its name {member.name!r}."
                    )
        listed = ", ".join(repr(w) for w in wires)
        raise self.fail(f"{option}: unknown choice {choice!r}; the choices are {listed}.")

    def _page_size(self) -> int:
        size: object = self.option("page_size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise self.fail("page_size must be a positive int.")
        if size > self.max_page_size:
            if not self._overridden("page_size"):
                return self.max_page_size  # the built-in default adapts to a smaller cap
            raise self.fail(f"page_size {size} exceeds Admin(max_page_size={self.max_page_size}).")
        return size

    def _flag(self, option: str) -> bool:
        value: object = self.option(option)
        if not isinstance(value, bool):
            raise self.fail(f"{option} must be True or False.")
        return value


def resolve_model_admin(
    admin_class: object,
    *,
    max_page_size: int,
    adapters: Sequence[FieldAdapter] = (),
    locales: Sequence[str] = ("en",),
    default_locale: str = "en",
    dialect_of: _DialectLookup | None = None,
) -> RegisteredModel:
    """Validate ``admin_class`` and return its resolved configuration.

    `LocalizedText` options resolve to one text per locale in `locales`
    (`Label`); their `str` value is the `default_locale` text. `dialect_of`
    names the database of the model's engine, which decides what a `Numeric`
    without a precision stores (#179); without it, such a column is
    unconstrained.
    """
    if (
        not isinstance(admin_class, type)
        or not issubclass(admin_class, ModelAdmin)
        or admin_class is ModelAdmin
    ):
        msg = f"register() expects a ModelAdmin subclass, got {admin_class!r}."
        raise ConfigurationError(msg)
    label = admin_class.__name__
    # `model` is also the class keyword, so it is never an option `_OPTIONS` may rename.
    model: object = getattr(admin_class, "model", None)
    if model is None:
        msg = f"{label}: no model; declare it as `class X(ModelAdmin, model=MyModel)`."
        raise ConfigurationError(msg)
    mapper: object = sa_inspect(model, raiseerr=False) if isinstance(model, type) else None
    if not isinstance(mapper, Mapper):
        msg = f"{label}: {model!r} is not a mapped SQLAlchemy class."
        raise ConfigurationError(msg)
    return _Validator(
        admin_class,
        mapper,
        max_page_size,
        adapters,
        locales=locales,
        default_locale=default_locale,
        dialect_of=dialect_of,
    ).resolve()


# Values the database cannot order meaningfully (or portably).
_UNSORTABLE: frozenset[FieldType] = frozenset({"json", "unsupported", "file", "image"})


#: `ModelAdmin.widgets` choices and the field types each one fits (ADR-0019 §9).
WIDGET_TYPES: Mapping[str, frozenset[FieldType]] = MappingProxyType(
    {
        "textarea": frozenset({"string"}),
        "email": frozenset({"string"}),
        "url": frozenset({"string"}),
        "tel": frozenset({"string"}),
        "color": frozenset({"string"}),
        "radio": frozenset({"enum", "boolean"}),
        "code": frozenset({"text", "json"}),
    }
)


def _sortable(
    list_display: Sequence[str],
    ordering: Sequence[tuple[str, bool]],
    field_specs: Mapping[str, FieldSpec],
) -> tuple[str, ...]:
    result: list[str] = []
    for field in (*list_display, *(f for f, _ in ordering)):
        spec = field_specs[field]
        if spec.adapter is not None and "order" not in spec.adapter.supports:
            continue  # adapted values may not sort as stored (B4)
        if field not in result and spec.type not in _UNSORTABLE:
            result.append(field)
    return tuple(result)


def label_field(registered: RegisteredModel) -> str:
    """Field used as the display label of a record in relations and choices.

    The first visible string/text field of `list_display` (then of all
    fields), falling back to the primary key. A model's `__str__` is never
    used: it could include excluded columns. Adapted fields are never labels
    (ADR-0019 B4): labels are searched, sorted and shown as stored values.
    """
    for name in (*registered.list_display, *registered.fields):
        spec = registered.field_specs[name]
        if (
            name not in registered.pk_fields
            and spec.type in {"string", "text"}
            and spec.adapter is None
        ):
            return name
    return registered.pk_field


def _managed_column_ids(mapper: Mapper[Any]) -> frozenset[int]:
    """Columns the mapper maintains itself: polymorphic discriminators and version ids."""
    ids: set[int] = set()
    for current in mapper.iterate_to_root():
        for column in (current.polymorphic_on, current.version_id_col):
            if isinstance(column, Column):
                ids.add(id(canonical_column(column)))
    return frozenset(ids)


# Acronyms may contain digits (``E2E``, ``S3``); ordinary words may end in digits (``Order2``).
_CLASS_NAME_WORD = re.compile(
    r"[A-Z][A-Z0-9]*(?=[A-Z][a-z]|[^A-Za-z0-9]|$)"  # acronym
    r"|[A-Z]?[a-z]+[0-9]*"  # word
    r"|[0-9]+"
)


def _humanize(class_name: str) -> str:
    words = _CLASS_NAME_WORD.findall(class_name) or [class_name]
    return " ".join([words[0], *(w if w.isupper() else w.lower() for w in words[1:])])


def _pluralize(name: str) -> str:
    lower = name.lower()
    if lower.endswith("y") and len(lower) > 1 and lower[-2] not in "aeiou":
        return name[:-1] + "ies"
    if lower.endswith(("s", "x", "z", "ch", "sh")):
        return name + "es"
    return name + "s"
