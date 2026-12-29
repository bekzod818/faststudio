"""Dashboard widget data: `GET /dashboard/{id}` (ADR-0024).

A widget is visible exactly when its model is registered and the admin may
view the model (permission and `has_view_permission` without an object, as
in `/meta`); otherwise its route answers `404`, like an unknown id. Data is
computed through the scoped builders in `faststudio.query._dashboard`, so
admins with different scopes see different numbers. Like list totals,
numbers do not apply the per-object `has_view_permission(obj)`.
"""

from __future__ import annotations

import enum
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import ColumnElement
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio._dashboard import ResolvedWidget, describe
from faststudio._i18n import Text, scope_locale, translate
from faststudio.api import _dashboard as numbers
from faststudio.api._authz import resolve_permissions, viewable
from faststudio.api._deps import DbSession
from faststudio.api._paths import API_PREFIX
from faststudio.api._scope import Scope
from faststudio.api._serialize import encode_pk, encode_value, relation_labels, to_row
from faststudio.api.auth import current_user, get_context
from faststudio.api.errors import ApiError
from faststudio.dashboard import Chart, Metric
from faststudio.introspection._fields import FieldSpec
from faststudio.query._dashboard import (
    bucket_source,
    category_chart_statement,
    category_rest_statement,
    date_chart_statement,
    metric_statement,
    records_statement,
)
from faststudio.registry import RegisteredModel
from faststudio.schemas.contract import (
    ChartData,
    ChartPoint,
    MetricData,
    RecordsData,
    WidgetData,
)

logger = logging.getLogger("faststudio.api")

# Every route resolves the admin's permissions first (ADR-0011 §5; route test).
router = APIRouter(
    prefix=API_PREFIX, dependencies=[Depends(current_user), Depends(resolve_permissions)]
)

#: One spelling per widget: its position without leading zeros.
_INDEX = re.compile(r"0|[1-9][0-9]?")
NULL_LABEL = Text("dashboard.none")
OTHER_LABEL = Text("dashboard.other")
_BOOLEAN_LABELS = {True: Text("dashboard.yes"), False: Text("dashboard.no")}


async def visible_widgets(request: Request) -> list[ResolvedWidget]:
    """Return the resolved widgets of models the admin may view, in declaration order."""
    names = await viewable(request)
    return [
        widget
        for widget in get_context(request).dashboard.listed()
        if widget.registered.identity in names
    ]


async def _widget_or_404(request: Request, raw: str) -> ResolvedWidget:
    if _INDEX.fullmatch(raw):
        found = get_context(request).dashboard.resolved(int(raw))
        if found is not None and found.registered.identity in await viewable(request):
            return found
    raise ApiError(404, "not_found")


@router.get("/dashboard/{id}", response_model=WidgetData)
async def widget_data(request: Request, id: str, session: DbSession) -> WidgetData:  # noqa: A002 - the contract's path name
    """Compute one widget within the admin's scope."""
    resolved = await _widget_or_404(request, id)
    scope = Scope(request)
    criterion = await scope.where(resolved.registered)
    widget = resolved.widget
    if isinstance(widget, Metric):
        statement = metric_statement(
            resolved.registered,
            aggregate=widget.aggregate,
            field=widget.field,
            filters=resolved.filters,
            criterion=criterion,
        )
        row = (await session.execute(statement)).one()
        value = _value(widget.aggregate, _spec(resolved.registered, widget.field), tuple(row))
        return WidgetData(MetricData(kind="metric", value=value))
    if isinstance(widget, Chart):
        chart = _ChartQuery(request, session, resolved, widget, scope)
        return WidgetData(await chart.run(criterion))
    statement = records_statement(
        resolved.registered,
        fields=resolved.fields,
        ordering=resolved.ordering,
        limit=widget.limit,
        criterion=criterion,
    )
    rows = (await session.execute(statement)).scalars().all()
    labels = await relation_labels(
        session,
        get_context(request).registry,
        resolved.registered,
        rows,
        resolved.fields,
        visible=await viewable(request),
        scope=scope,
    )
    return WidgetData(
        RecordsData(
            kind="records",
            rows=[
                to_row(resolved.registered, row, resolved.fields, label)
                for row, label in zip(rows, labels, strict=True)
            ],
        )
    )


def _spec(registered: RegisteredModel, field: str | None) -> FieldSpec | None:
    return None if field is None else registered.field_specs[field]


def _value(
    aggregate: numbers.Aggregate, spec: FieldSpec | None, values: Sequence[object]
) -> numbers.Number:
    """Normalize one aggregate; `avg` arrives as `(sum, count)`."""
    if aggregate == "avg" and spec is not None:
        return numbers.normalize("avg", spec, numbers.mean(spec, values[0], values[1]))
    return numbers.normalize(aggregate, spec, values[0])


def _rank(aggregate: numbers.Aggregate, spec: FieldSpec | None, values: Sequence[object]) -> object:
    """Return the value a category is ranked by (a sum of only NULLs ranks as 0, as shown)."""
    if aggregate == "avg" and spec is not None:
        return numbers.mean(spec, values[0], values[1])
    if aggregate == "sum" and values[0] is None:
        return 0
    return values[0]


def _key_order(key: object) -> object:
    """Return the sort key of a category key: enums by their wire name."""
    return key.name if isinstance(key, enum.Enum) else key


@dataclass(frozen=True, slots=True)
class _Group:
    key: object
    rank: object
    value: numbers.Number


@dataclass(frozen=True, slots=True)
class _ChartQuery:
    request: Request
    session: AsyncSession
    resolved: ResolvedWidget
    chart: Chart
    scope: Scope

    @property
    def value_spec(self) -> FieldSpec | None:
        return _spec(self.resolved.registered, self.chart.field)

    async def run(self, criterion: ColumnElement[bool]) -> ChartData:
        if self.chart.bucket is not None:
            return await self._dates(criterion, self.chart.bucket)
        return await self._categories(criterion)

    def _fail(self, message: str) -> ApiError:
        logger.error(
            "Dashboard widget %s of %s: %s",
            describe(self.resolved.index, self.chart),
            self.resolved.registered.identity,
            message,
        )
        return ApiError(500, "internal_error")

    async def _dates(self, criterion: ColumnElement[bool], bucket: numbers.Bucket) -> ChartData:
        registered, chart = self.resolved.registered, self.chart
        dialect = self.session.get_bind(registered.model).dialect.name
        starts, end = numbers.bucket_window(bucket, chart.limit, numbers.utc_now().date())
        statement = date_chart_statement(
            registered,
            group_by=chart.group_by,
            source=bucket_source(registered.field_specs[chart.group_by], dialect),
            bucket=bucket,
            aggregate=chart.aggregate,
            field=chart.field,
            filters=self.resolved.filters,
            start=starts[0],
            end=end,
            dialect=dialect,
            criterion=criterion,
        )
        found: dict[object, numbers.Number] = {}
        for row in (await self.session.execute(statement)).all():
            try:
                day = numbers.as_bucket_date(row[0])
            except ValueError as exc:
                raise self._fail(str(exc)) from None
            if day is None:
                # E.g. MySQL CONVERT_TZ with a named session time zone and no zone tables.
                raise self._fail(
                    f"NULL date bucket from a non-NULL value of {chart.group_by!r} on "
                    f"{dialect}; with MySQL TIMESTAMP columns, use an offset session "
                    "time_zone or load the server's time zone tables."
                )
            start = numbers.bucket_start(bucket, day)
            if start != day or not starts[0] <= day < end:
                raise self._fail(f"date bucket outside the window on {dialect}")
            found[day] = _value(chart.aggregate, self.value_spec, tuple(row)[1:])
        empty = numbers.normalize(chart.aggregate, self.value_spec, None)
        points = [
            ChartPoint(
                key=numbers.bucket_key(bucket, start),
                label=numbers.bucket_key(bucket, start),
                value=found.get(start, empty),
                other=False,
            )
            for start in starts
        ]
        return ChartData(kind="chart", points=points, truncated=False)

    async def _categories(self, criterion: ColumnElement[bool]) -> ChartData:
        registered, chart = self.resolved.registered, self.chart
        group_spec = registered.field_specs[chart.group_by]
        # Enum and boolean groups are few: fetch all and rank in Python, so ties
        # break by the wire key on every database (PostgreSQL and MySQL sort
        # native enums by declaration). Foreign keys are capped in SQL.
        capped = group_spec.type == "foreign_key"
        statement = category_chart_statement(
            registered,
            group_by=chart.group_by,
            aggregate=chart.aggregate,
            field=chart.field,
            filters=self.resolved.filters,
            limit=chart.limit + 1 if capped else None,
            criterion=criterion,
        )
        groups = [
            _Group(
                key=row[0],
                rank=_rank(chart.aggregate, self.value_spec, tuple(row)[1:]),
                value=_value(chart.aggregate, self.value_spec, tuple(row)[1:]),
            )
            for row in (await self.session.execute(statement)).all()
        ]
        groups.sort(key=lambda g: (g.key is None, _key_order(g.key) if g.key is not None else 0))
        ranked = sorted((g for g in groups if g.rank is not None), key=_by_rank, reverse=True)
        ranked += [g for g in groups if g.rank is None]
        top, more = ranked[: chart.limit], len(ranked) > chart.limit
        points = await self._points(group_spec, top)
        truncated = False
        if more and chart.aggregate in {"count", "sum"}:
            rest = category_rest_statement(
                registered,
                group_by=chart.group_by,
                aggregate=chart.aggregate,
                field=chart.field,
                filters=self.resolved.filters,
                top=[group.key for group in top],
                criterion=criterion,
            )
            row = (await self.session.execute(rest)).one()
            value = _value(chart.aggregate, self.value_spec, tuple(row))
            points.append(
                ChartPoint(key=None, label=self._text(OTHER_LABEL), value=value, other=True)
            )
        elif more:
            truncated = True
        return ChartData(kind="chart", points=points, truncated=truncated)

    def _text(self, text: Text) -> str:
        """Return a built-in label in the request locale."""
        return text.render(scope_locale(self.request.scope))

    async def _points(self, spec: FieldSpec, groups: list[_Group]) -> list[ChartPoint]:
        labels = await self._labels(spec, [g.key for g in groups if g.key is not None])
        points: list[ChartPoint] = []
        for group in groups:
            if group.key is None:
                key: str | int | float | bool | None = None
                label = self._text(NULL_LABEL)
            elif isinstance(group.key, bool) and spec.type == "boolean":
                key, label = group.key, self._text(_BOOLEAN_LABELS[group.key])
            else:
                wire = encode_value(
                    spec.relation.value_type if spec.relation is not None else spec.type,
                    group.key,
                )
                key = wire if isinstance(wire, str | int | float) else str(wire)
                label = labels.get(key, str(key))
            points.append(ChartPoint(key=key, label=label, value=group.value, other=False))
        return points

    async def _labels(self, spec: FieldSpec, keys: list[object]) -> dict[object, str]:
        """Return labels by wire key: enum choice labels, or foreign-key labels by list rules."""
        if spec.relation is None:
            locale = scope_locale(self.request.scope)  # `choice_labels` (ADR-0033)
            return {choice.value: translate(choice.label, locale) for choice in spec.choices or ()}
        rows = [SimpleNamespace(**{spec.name: key}) for key in keys]
        found = await relation_labels(
            self.session,
            get_context(self.request).registry,
            self.resolved.registered,
            rows,
            [spec.name],
            visible=await viewable(self.request),
            scope=self.scope,
        )
        result: dict[object, str] = {}
        for key, label in zip(keys, found, strict=True):
            wire = encode_value(spec.relation.value_type, key)
            # The key itself when the target is hidden, unregistered or gone (A1, ADR-0014).
            result[wire] = label.get(spec.name, encode_pk(key))
        return result


def _by_rank(group: _Group) -> Any:  # noqa: ANN401 - numbers or dates of one column
    return group.rank
