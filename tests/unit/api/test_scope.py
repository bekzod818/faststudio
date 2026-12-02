"""`visible_rows` answers are validated before use (ADR-0014 point 1)."""

from __future__ import annotations

import pytest
from sqlalchemy import ColumnElement, exists, false, select, true
from starlette.requests import Request

from faststudio import ConfigurationError, ModelAdmin
from faststudio.api._scope import Scope, validated_criterion
from faststudio.auth.permissions import current_admin
from faststudio.registry import RegisteredModel, resolve_model_admin
from tests.factories.models import Engineer, Team, User


class TeamAdmin(ModelAdmin, model=Team):
    list_display = ("id", "name")


class EngineerAdmin(ModelAdmin, model=Engineer):
    list_display = ("id", "language")


def _registered(admin_class: type[ModelAdmin]) -> RegisteredModel:
    return resolve_model_admin(admin_class, max_page_size=100)


def test_none_means_every_row() -> None:
    assert validated_criterion(_registered(TeamAdmin), None) is None


@pytest.mark.parametrize(
    "criterion",
    [
        Team.name == "core",
        true(),
        false(),
        exists().where(User.team_id == Team.id),  # other tables inside a subquery
        Team.id.in_(select(User.team_id)),
    ],
)
def test_criteria_on_the_models_own_tables_are_accepted(criterion: object) -> None:
    assert validated_criterion(_registered(TeamAdmin), criterion) is criterion


def test_joined_inheritance_may_use_every_table_of_the_mapper() -> None:
    criterion = (Engineer.language == "python") & (Engineer.kind == "engineer")
    assert validated_criterion(_registered(EngineerAdmin), criterion) is criterion


@pytest.mark.parametrize(
    "answer", [True, False, "name = 'core'", 1, object(), Team.id, Team.name + "x"]
)
def test_anything_but_a_boolean_criterion_is_a_type_error(answer: object) -> None:
    """Non-boolean columns are refused: SQLite would treat them as truthy filters."""
    with pytest.raises(TypeError, match=r"must return a SQLAlchemy criterion"):
        validated_criterion(_registered(TeamAdmin), answer)


def test_other_tables_at_the_top_level_are_refused() -> None:
    """An uncorrelated `User.email == x` would turn into a cartesian filter."""
    with pytest.raises(TypeError, match=r"only the model's own tables"):
        validated_criterion(_registered(TeamAdmin), User.email == "a@example.com")


def test_current_admin_outside_an_admin_request() -> None:
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    with pytest.raises(ConfigurationError, match=r"current_admin\(\) works only"):
        current_admin(request)


async def test_every_scope_of_a_request_shares_one_answer_per_model() -> None:
    calls: list[str] = []

    class CountingAdmin(ModelAdmin, model=Team):
        list_display = ("id", "name")

        @classmethod
        async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
            del request
            calls.append(cls.__name__)
            return Team.name == "core"

    registered = _registered(CountingAdmin)
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    first = await Scope(request).criterion(registered)
    second = await Scope(request).where(registered)
    assert first is second
    assert calls == ["CountingAdmin"]
