"""Dashboard widgets of one Admin: validation against registered models (ADR-0024 §2; private).

`Admin(dashboard=...)` checks the list itself; each `register()` call
resolves the widgets of the model it registers against that model's
allowlists. Request code reads only `ResolvedWidget`s: a widget whose model
was never registered has none, so it is never listed or computed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import TypeAlias

from faststudio._i18n.labels import require_fallback
from faststudio.api.errors import ApiError
from faststudio.dashboard import Chart, Metric, RecentRecords
from faststudio.exceptions import ConfigurationError
from faststudio.introspection._fields import FieldSpec
from faststudio.introspection._filters import RANGE_KINDS, filter_kind

# The list filter's own parser, so `where` accepts exactly the `?filter[...]` values.
from faststudio.query._params import _filter_value
from faststudio.registry import RegisteredModel

logger = logging.getLogger("faststudio")

Widget: TypeAlias = Metric | RecentRecords | Chart

#: Most widgets on one dashboard (ADR-0024 §1).
MAX_WIDGETS = 24
NUMERIC = frozenset({"integer", "float", "decimal"})
ORDERED = NUMERIC | {"date", "datetime"}
CATEGORIES = frozenset({"enum", "boolean", "foreign_key"})
DATES = frozenset({"date", "datetime"})


@dataclass(frozen=True, slots=True)
class ResolvedWidget:
    """A widget checked against its registered model; request code reads only these."""

    index: int
    widget: Widget
    registered: RegisteredModel
    #: `where`, converted like list filter values (field -> Python value).
    filters: Mapping[str, object]
    #: RecentRecords: `(field, descending)` pairs; empty otherwise.
    ordering: tuple[tuple[str, bool], ...] = ()
    #: RecentRecords: the columns shown; empty otherwise.
    fields: tuple[str, ...] = ()


def validate_dashboard(value: object, default_locale: str = "en") -> tuple[Widget, ...]:
    """Check `Admin(dashboard=...)`: a list or tuple of at most 24 widgets.

    A title mapping needs a text for `default_locale` or `en` (ADR-0025 §5).
    """
    if isinstance(value, str) or not isinstance(value, list | tuple):
        msg = "dashboard must be a list or tuple of faststudio.dashboard widgets."
        raise ConfigurationError(msg)
    if len(value) > MAX_WIDGETS:
        msg = f"dashboard holds at most {MAX_WIDGETS} widgets, got {len(value)}."
        raise ConfigurationError(msg)
    for index, widget in enumerate(value):
        if not isinstance(widget, Metric | RecentRecords | Chart):
            msg = (
                f"dashboard[{index}] must be a faststudio.dashboard widget "
                f"(Metric, RecentRecords or Chart), got {widget!r}."
            )
            raise ConfigurationError(msg)
        require_fallback(widget.title, "title", default_locale, _failing(index, widget))
    return tuple(value)


def _failing(index: int, widget: Widget) -> Callable[[str], ConfigurationError]:
    prefix = describe(index, widget)
    return lambda message: ConfigurationError(f"{prefix}: {message}")


def describe(index: int, widget: Widget) -> str:
    """Return `dashboard[i] (Kind 'title')`, for messages."""
    title = widget.title if isinstance(widget.title, str) else dict(widget.title)
    return f"dashboard[{index}] ({type(widget).__name__} {title!r})"


class Dashboard:
    """The widgets of one Admin and those resolved so far."""

    def __init__(self, widgets: Sequence[Widget]) -> None:
        """Hold `widgets` (already checked by `validate_dashboard`)."""
        self.widgets: tuple[Widget, ...] = tuple(widgets)
        self._resolved: dict[int, ResolvedWidget] = {}
        self._warned = False

    def resolve(self, registered: RegisteredModel) -> dict[int, ResolvedWidget]:
        """Check the widgets of `registered`'s model; nothing is stored yet.

        Raises:
            ConfigurationError: naming the ModelAdmin and the widget.

        """
        return {
            index: _Resolver(index, widget, registered).resolve()
            for index, widget in enumerate(self.widgets)
            if widget.model is registered.model
        }

    def store(self, resolved: Mapping[int, ResolvedWidget]) -> None:
        """Keep widgets resolved by a `register()` that succeeded."""
        self._resolved.update(resolved)

    def resolved(self, index: int) -> ResolvedWidget | None:
        """Return the resolved widget at `index`, or None (unknown, or its model unregistered)."""
        return self._resolved.get(index)

    def listed(self) -> list[ResolvedWidget]:
        """Return the resolved widgets in declaration order."""
        return [self._resolved[i] for i in sorted(self._resolved)]

    def warn_unregistered_once(self) -> None:
        """Log the widgets whose model is not registered, the first time only."""
        if self._warned:
            return
        self._warned = True
        missing = [
            f"{describe(index, widget)}: {widget.model.__name__} is not registered"
            for index, widget in enumerate(self.widgets)
            if index not in self._resolved
        ]
        if missing:
            logger.warning(
                "Dashboard widgets left out (register their models with admin.register): %s.",
                "; ".join(missing),
            )


@dataclass(frozen=True, slots=True)
class _Resolver:
    index: int
    widget: Widget
    registered: RegisteredModel

    def fail(self, message: str) -> ConfigurationError:
        name = self.registered.admin_class.__name__
        return ConfigurationError(f"{name}: {describe(self.index, self.widget)}: {message}")

    def resolve(self) -> ResolvedWidget:
        widget = self.widget
        if isinstance(widget, RecentRecords):
            return ResolvedWidget(
                index=self.index,
                widget=widget,
                registered=self.registered,
                filters=MappingProxyType({}),
                ordering=self._ordering(widget.ordering),
                fields=self._fields(widget.fields),
            )
        if widget.field is not None:
            allowed = NUMERIC if widget.aggregate in {"sum", "avg"} else ORDERED
            spec = self._column("field", widget.field)
            if spec.type not in allowed:
                kinds = "numeric" if allowed is NUMERIC else "numeric, date or datetime"
                raise self.fail(
                    f"field: {widget.field!r} is not a {kinds} field "
                    f"(aggregate {widget.aggregate!r})."
                )
        if isinstance(widget, Chart):
            self._group_by(widget)
        return ResolvedWidget(
            index=self.index,
            widget=widget,
            registered=self.registered,
            filters=self._filters(widget.where or {}),
        )

    def _column(self, option: str, name: str) -> FieldSpec:
        """Return the spec of a visible, non-adapted column field of the model."""
        registered = self.registered
        if name in registered.exclude:
            raise self.fail(f"{option}: {name!r} is excluded and cannot be used here.")
        spec = registered.field_specs.get(name)
        if spec is None:
            raise self.fail(
                f"{option}: unknown field {name!r}. Column fields: "
                f"{', '.join(registered.field_specs)}."
            )
        if spec.adapter is not None:
            raise self.fail(
                f"{option}: {name!r} uses a field adapter; widgets aggregate and group "
                "stored values, so adapted fields cannot be used here."
            )
        return spec

    def _group_by(self, chart: Chart) -> None:
        spec = self._column("group_by", chart.group_by)
        if chart.bucket is None:
            if spec.type in DATES:
                raise self.fail(
                    f"group_by: {chart.group_by!r} is a date; set bucket to 'day', 'week' "
                    "or 'month'."
                )
            if spec.type not in CATEGORIES:
                raise self.fail(
                    f"group_by: {chart.group_by!r} must be an enum, boolean or foreign-key "
                    f"field, or a date or datetime field with a bucket; it is {spec.type!r}."
                )
        elif spec.type not in DATES:
            raise self.fail(
                f"bucket needs a date or datetime group_by; {chart.group_by!r} is {spec.type!r}."
            )

    def _filters(self, where: Mapping[str, str | bool | None]) -> Mapping[str, object]:
        """Convert `where` like list filter values (ADR-0024 §3)."""
        filters: dict[str, object] = {}
        for name, value in where.items():
            if name not in self.registered.list_filter:
                raise self.fail(
                    f"where: {name!r} is not in list_filter; where uses the list's filters."
                )
            kind = filter_kind(self.registered.field_specs[name])
            if kind in RANGE_KINDS:
                raise self.fail(
                    f"where: {name!r} is a range filter; where takes only equality "
                    "filters (boolean, choice or relation) in this version (ADR-0032)."
                )
            if kind == "relation" and not (value is None or isinstance(value, str)):
                raise self.fail(
                    f"where[{name!r}]: a relation filter takes its key as a string "
                    "(like the list's filter[...] parameter), or None."
                )
            raw = "null" if value is None else ("true" if value else "false")
            if isinstance(value, str):
                raw = value
            try:
                filters[name] = _filter_value(self.registered, name, raw)
            except ApiError:  # a refused value, or a failing field adapter (logged)
                raise self.fail(
                    f"where[{name!r}]: the value is not one of the filter's allowed values."
                ) from None
        return MappingProxyType(filters)

    def _ordering(self, ordering: Sequence[str]) -> tuple[tuple[str, bool], ...]:
        result: list[tuple[str, bool]] = []
        for entry in ordering:
            descending = entry.startswith("-")
            name = entry[1:] if descending else entry
            if name not in self.registered.sortable_fields:
                raise self.fail(
                    f"ordering: {name!r} is not sortable in the list (sortable: "
                    f"{', '.join(self.registered.sortable_fields) or 'none'})."
                )
            result.append((name, descending))
        return tuple(result)

    def _fields(self, fields: Sequence[str] | None) -> tuple[str, ...]:
        """Check `fields` like list_display: visible column fields."""
        if fields is None:
            return self.registered.list_display
        for name in fields:
            if name in self.registered.exclude:
                raise self.fail(f"fields: {name!r} is excluded and cannot be used here.")
            if name not in self.registered.field_specs:
                raise self.fail(
                    f"fields: unknown field {name!r}. Column fields: "
                    f"{', '.join(self.registered.field_specs)}."
                )
        return tuple(fields)
