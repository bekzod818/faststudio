"""Escalation rules: nobody grants more than they hold (ADR-0011 §6, A2; threat model T9).

Enforced by core on create, update and delete, before the account guard, for
every admin who does not hold `ALL`:

- only `ALL` may change the superuser-like flag, or edit or delete an account
  that holds `ALL`;
- the codenames a write could give anyone (user or group grants, group
  membership, from either side of the relationship, or renaming a
  permission) must all be held by the actor.

The check uses a conservative closed form with a fixed number of queries,
computed from the write's intent in its transaction, after locking the
affected group and user rows in primary-key order. Removals never escalate.
The backend only declares where its data lives (`PermissionSchema`) and
resolves accounts; the rules themselves live here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import Column, UniqueConstraint, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapper

from faststudio.api._many import bind_to
from faststudio.api.errors import ApiError
from faststudio.auth.capabilities import (
    AllPermissions,
    BackendCapabilities,
    PermissionBackend,
    Permissions,
    PermissionSchema,
    covers,
    holds,
)
from faststudio.auth.guard import WriteIntent
from faststudio.exceptions import ConfigurationError
from faststudio.introspection._many import ManyToManyLink, NotPlainError, plain_many_to_many
from faststudio.query._many import chunks
from faststudio.registry import RegisteredModel

Side = Literal["user", "group", "permission"]
Kind = Literal[
    "user_permissions",
    "user_groups",
    "group_permissions",
    "group_users",
    "permission_groups",
    "permission_users",
]

#: Each declared relationship: the side declaring it and the side it targets.
_KINDS: dict[Kind, tuple[Side, Side]] = {
    "user_permissions": ("user", "permission"),
    "user_groups": ("user", "group"),
    "group_permissions": ("group", "permission"),
    "group_users": ("group", "user"),
    "permission_groups": ("permission", "group"),
    "permission_users": ("permission", "user"),
}


def _forbidden() -> ApiError:
    return ApiError(403, "forbidden")


def _require_single_keys(models: Iterable[type[Any]]) -> None:
    """Refuse composite keys on user, group and permission models (ADR-0020 §7).

    Their keys are locked, compared and resolved as single values.
    """
    for model in models:
        if len(_mapper(model).primary_key) != 1:
            msg = (
                f"PermissionSchema: {model.__name__} has a composite primary key; user, "
                "group and permission models need a single-column key (ADR-0020)."
            )
            raise ConfigurationError(msg)


@dataclass(frozen=True, slots=True)
class EscalationRules:
    """A validated `PermissionSchema`: models, links and codename column."""

    models: Mapping[Side, type[Any]]
    #: Relationship name on its side's model -> (kind, link).
    links: Mapping[Side, Mapping[str, tuple[Kind, ManyToManyLink]]]
    codename: Column[Any]
    #: Mapped attribute holding the codename (may differ from the column name).
    codename_attr: str = ""
    #: Column holding the permission's name (`PermissionSchema.name_field`), if any.
    name_column: Column[Any] | None = None
    #: Association tables of the declared relationships (never registrable).
    tables: frozenset[Any] = field(default_factory=frozenset)

    @classmethod
    def from_capabilities(cls, capabilities: BackendCapabilities) -> EscalationRules | None:
        """Validate `BackendCapabilities.permission_schema` at startup (None without one).

        Raises:
            ConfigurationError: on a relationship that is missing, not a plain
                many-to-many or not between the declared models, an unknown
                codename column, a schema without a permission backend, or an
                account guard that does not cover the schema's user model.

        """
        schema: object = capabilities.permission_schema
        if schema is None:
            return None
        if not isinstance(schema, PermissionSchema):  # untyped backends
            msg = "BackendCapabilities.permission_schema must be a PermissionSchema or None."
            raise ConfigurationError(msg)
        if capabilities.permissions is None:
            msg = "A PermissionSchema needs BackendCapabilities.permissions to resolve accounts."
            raise ConfigurationError(msg)
        models: dict[Side, type[Any]] = {
            "user": schema.user_model,
            "permission": schema.permission_model,
        }
        if schema.group_model is not None:
            models["group"] = schema.group_model
        _require_single_keys(models.values())
        links: dict[Side, dict[str, tuple[Kind, ManyToManyLink]]] = {side: {} for side in models}
        tables = set()
        for kind, (side, target) in _KINDS.items():
            name: str | None = getattr(schema, kind)
            if name is None:
                continue
            if side not in models or target not in models:
                msg = f"PermissionSchema.{kind} needs a group_model."
                raise ConfigurationError(msg)
            link = _link(models[side], name, kind, models[target])
            links[side][name] = (kind, link)
            tables.add(link.secondary)
        if (
            "group" in models
            and schema.group_permissions is None
            and schema.permission_groups is None
        ):
            # Without it core could not tell what joining a group grants.
            msg = (
                "PermissionSchema with a group_model must name group_permissions or "
                "permission_groups (read to compute what a group grants)."
            )
            raise ConfigurationError(msg)
        if (
            schema.name_field is not None
            and schema.name_field not in _mapper(models["permission"]).columns
        ):
            msg = (
                f"PermissionSchema.name_field {schema.name_field!r} is not a column of "
                f"{models['permission'].__name__}."
            )
            raise ConfigurationError(msg)
        codename = _mapper(models["permission"]).columns.get(schema.codename_field)
        if codename is not None and not _is_unique(codename):
            msg = (
                f"PermissionSchema.codename_field {schema.codename_field!r} must be unique "
                f"(unique=True or a unique index on {models['permission'].__name__})."
            )
            raise ConfigurationError(msg)
        if codename is None:
            msg = (
                f"PermissionSchema.codename_field {schema.codename_field!r} is not a column "
                f"of {models['permission'].__name__}."
            )
            raise ConfigurationError(msg)
        guard = capabilities.account_guard
        if guard is None or not guard.guards(schema.user_model):
            # "An account holding ALL" and resolve_accounts() keys refer to that model.
            msg = (
                "A PermissionSchema needs BackendCapabilities.account_guard covering its "
                "user_model, so accounts holding every permission are protected."
            )
            raise ConfigurationError(msg)
        return cls(
            models=models,
            links=links,
            codename=codename,
            codename_attr=schema.codename_field,
            name_column=(
                None
                if schema.name_field is None
                else _mapper(models["permission"]).columns[schema.name_field]
            ),
            tables=frozenset(tables),
        )

    def side_of(self, model: type[Any]) -> Side | None:
        """Return which side `model` is (a mapped subclass counts)."""
        mapper = sa_inspect(model)
        for side, side_model in self.models.items():
            if mapper.isa(_mapper(side_model)):
                return side
        return None

    def check_model(self, registered: RegisteredModel) -> None:
        """Refuse registrations that would write permissions past the rules.

        Raises:
            ConfigurationError: for a model mapping a declared association
                table, or an opted-in many-to-many field over such a table
                that is not a declared side.

        """
        mapper = sa_inspect(registered.model)
        for side_model in self.models.values():
            side_mapper = _mapper(side_model)
            if set(mapper.tables) & set(side_mapper.tables) and not mapper.isa(side_mapper):
                msg = (
                    f"{registered.model.__name__} maps a table of {side_model.__name__}, which "
                    "the backend's PermissionSchema declares. Register "
                    f"{side_model.__name__} (or a subclass) instead, so the escalation rules "
                    "apply to its writes (ADR-0011)."
                )
                raise ConfigurationError(msg)
        if set(mapper.tables) & self.tables:
            msg = (
                f"{registered.model.__name__} maps a permission association table; writes "
                "to it would bypass the escalation rules (ADR-0011)."
            )
            raise ConfigurationError(msg)
        self._refuse_undeclared_association(registered)
        side = self.side_of(registered.model)
        declared = self.links.get(side, {}) if side is not None else {}
        for name, many in registered.many_to_many.items():
            if many.readonly or many.link.secondary not in self.tables or name in declared:
                continue
            msg = (
                f"{registered.admin_class.__name__}: many_to_many {name!r} writes a permission "
                "association table but is not declared in the backend's PermissionSchema; "
                "make it readonly or declare it (ADR-0011)."
            )
            raise ConfigurationError(msg)

    def _refuse_undeclared_association(self, registered: RegisteredModel) -> None:
        """Refuse a composite key that links two schema sides (ADR-0020 §7).

        Such a model is an association class over a user, group or permission
        link table the schema does not declare; its rows could grant access past
        the escalation rules. Ordinary composite keys reference at most one side.
        """
        if len(registered.pk_fields) < 2:  # noqa: PLR2004 - a composite key
            return
        side_tables = {side: set(_mapper(model).tables) for side, model in self.models.items()}
        linked: set[Side] = set()
        for key in sa_inspect(registered.model).primary_key:
            for fk in key.foreign_keys:
                linked.update(s for s, tables in side_tables.items() if fk.column.table in tables)
        if len(linked) > 1:
            msg = (
                f"{registered.model.__name__} has a composite primary key referencing "
                f"{' and '.join(sorted(linked))} models of the backend's PermissionSchema; an "
                "association between them must be declared in the schema (ADR-0011, ADR-0020)."
            )
            raise ConfigurationError(msg)

    # ------------------------------------------------------------------ queries

    async def _lock(self, session: AsyncSession, side: Side, keys: Iterable[object]) -> None:
        """Lock rows of one side in primary-key order (no-op on SQLite)."""
        model = self.models[side]
        pk = _mapper(model).primary_key[0]
        ordered = _ordered(keys)
        for chunk in chunks(ordered):
            await session.execute(
                select(pk).where(pk.in_(chunk)).order_by(pk).with_for_update(),
                bind_arguments=bind_to(model),
            )

    async def _codenames(self, session: AsyncSession, keys: Iterable[object]) -> set[str]:
        """Codenames of the permission rows `keys`."""
        model = self.models["permission"]
        pk = _mapper(model).primary_key[0]
        found: set[str] = set()
        for chunk in chunks(_ordered(keys)):
            rows = await session.scalars(
                select(self.codename).where(pk.in_(chunk)), bind_arguments=bind_to(model)
            )
            found.update(rows)
        return found

    async def _group_codenames(self, session: AsyncSession, groups: Iterable[object]) -> set[str]:
        """Codenames granted by the groups `groups` (their current permissions)."""
        found: set[str] = set()
        group_links = self.links.get("group", {})
        link = next((ln for kind, ln in group_links.values() if kind == "group_permissions"), None)
        if link is None:
            link = self._reverse("permission", "permission_groups")
            if link is None:
                return found  # pragma: no cover - from_capabilities requires one of the two
            group_fk, permission_fk = link.remote_fk, link.local_fk
        else:
            group_fk, permission_fk = link.local_fk, link.remote_fk
        permission = self.models["permission"]
        pk = _mapper(permission).primary_key[0]
        for chunk in chunks(_ordered(groups)):
            rows = await session.scalars(
                select(self.codename)
                .join(link.secondary, permission_fk == pk)
                .where(group_fk.in_(chunk)),
                bind_arguments=bind_to(permission),
            )
            found.update(rows)
        return found

    def _reverse(self, side: Side, kind: Kind) -> ManyToManyLink | None:
        return next((ln for k, ln in self.links.get(side, {}).values() if k == kind), None)

    # ------------------------------------------------------------------ the rule

    async def gains(
        self,
        session: AsyncSession,
        backend: PermissionBackend,
        registered: RegisteredModel,
        intent: WriteIntent,
        added: Mapping[str, Sequence[object]],
    ) -> set[str]:
        """Return every codename this write could give anyone (conservative).

        `added` maps each declared field the write changes to the keys it adds.
        """
        side = self.side_of(registered.model)
        if side is None or intent.action == "delete":
            return set()  # removals never escalate
        declared = self.links.get(side, {})
        by_kind: dict[Kind, list[object]] = {}
        for name, keys in added.items():
            if name in declared and keys:
                by_kind[declared[name][0]] = list(keys)
        pk = None if intent.action == "create" else getattr(intent.obj, registered.pk_field)
        gains: set[str] = set()

        if side == "permission":
            current = None if pk is None else getattr(intent.obj, self.codename_attr)
            new = intent.changes.get(self.codename_attr, current)
            renamed = pk is not None and new != current
            if renamed and isinstance(new, str):
                gains.add(new)  # everyone holding this permission now holds `new`
            code = {new} if isinstance(new, str) else set()
            if "permission_groups" in by_kind:
                await self._lock(session, "group", by_kind["permission_groups"])
                gains |= code
            users = by_kind.get("permission_users", [])
            if users:
                await self._lock(session, "user", users)
                gains |= await _new_for(session, backend, users, code)
            return gains

        if side == "group":
            group_keys = [*([] if pk is None else [pk])]
            added_codes = await self._codenames(session, by_kind.get("group_permissions", []))
            gains |= added_codes
            users = by_kind.get("group_users", [])
            if users:
                await self._lock(session, "group", group_keys)
                await self._lock(session, "user", users)
                held = await self._group_codenames(session, group_keys) | added_codes
                gains |= await _new_for(session, backend, users, held)
            return gains

        # side == "user": what this one user would gain.
        groups = by_kind.get("user_groups", [])
        permissions = by_kind.get("user_permissions", [])
        if not groups and not permissions:
            return gains
        await self._lock(session, "group", groups)
        if pk is not None:
            await self._lock(session, "user", [pk])
        gained = await self._group_codenames(session, groups) | await self._codenames(
            session, permissions
        )
        if pk is None:
            return gained  # a new account holds nothing yet
        return await _new_for(session, backend, [pk], gained)


async def _new_for(
    session: AsyncSession, backend: PermissionBackend, users: Sequence[object], codes: set[str]
) -> set[str]:
    """Codenames in `codes` that at least one of `users` does not hold yet."""
    if not codes:
        return set()
    before = await backend.resolve_accounts(session, users)
    gained: set[str] = set()
    for user in users:
        held: Permissions = before.get(user, frozenset())
        gained |= {code for code in codes if not holds(held, code)}
    return gained


def _ordered(keys: Iterable[object]) -> list[Any]:
    """Distinct primary keys in key order (locks are taken in this order), else by repr."""
    distinct: list[Any] = list(set(keys))
    try:
        return sorted(distinct)
    except TypeError:  # pragma: no cover - single-column keys of one model compare
        return sorted(distinct, key=repr)


def _is_unique(column: Column[Any]) -> bool:
    """Return True if a unique constraint or index covers exactly `column`."""
    if column.unique or (column.primary_key and len(column.table.primary_key.columns) == 1):
        return True
    table = column.table
    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint) and list(constraint.columns) == [column]:
            return True
    return any(bool(index.unique) and list(index.columns) == [column] for index in table.indexes)


def _mapper(model: type[Any]) -> Mapper[Any]:
    mapper = sa_inspect(model, raiseerr=False)
    if not isinstance(mapper, Mapper):
        msg = f"PermissionSchema: {model!r} is not a mapped SQLAlchemy class."
        raise ConfigurationError(msg)
    return mapper


def _link(model: type[Any], name: str, kind: str, target: type[Any]) -> ManyToManyLink:
    relationship = _mapper(model).relationships.get(name)
    if relationship is None:
        msg = f"PermissionSchema.{kind}: {model.__name__} has no relationship {name!r}."
        raise ConfigurationError(msg)
    try:
        link = plain_many_to_many(relationship)
    except NotPlainError as exc:
        msg = f"PermissionSchema.{kind}: {model.__name__}.{name} is not usable: {exc.reason}."
        raise ConfigurationError(msg) from None
    if link.target_model is not target:
        msg = (
            f"PermissionSchema.{kind}: {model.__name__}.{name} targets "
            f"{link.target_model.__name__}, not {target.__name__}."
        )
        raise ConfigurationError(msg)
    return link


async def check_escalation(
    session: AsyncSession,
    *,
    capabilities: BackendCapabilities,
    rules: EscalationRules | None,
    actor: Permissions,
    registered: RegisteredModel,
    intent: WriteIntent,
    added: Mapping[str, Sequence[object]],
) -> None:
    """Raise `403 forbidden` if the write would give anyone more than the actor holds."""
    backend = capabilities.permissions
    if isinstance(actor, AllPermissions) or backend is None:
        return  # holds everything (always so without a permission backend)
    guard = capabilities.account_guard
    if guard is not None and guard.guards(registered.model):
        if intent.action != "create":
            # Lock the account and re-read it: a concurrent promotion must not be
            # judged from the copy loaded before any lock (no-op lock on SQLite,
            # where the write lock serializes writers).
            try:
                await session.refresh(intent.obj, with_for_update=True)
            except InvalidRequestError:  # deleted by a concurrent request: a lost race
                raise ApiError(409, "conflict") from None
        flag = guard.admin_flag(registered.model)
        if flag is not None and flag in intent.changes:
            value = intent.changes[flag]
            if (intent.action == "create" and value is True) or (
                intent.action == "update" and value != getattr(intent.obj, flag)
            ):
                raise _forbidden()
        if intent.action != "create":
            # The locked re-read above is current; the backend's resolve_accounts
            # may read a snapshot (InnoDB REPEATABLE READ) that predates a
            # concurrent promotion. A superuser-like flag set now decides alone.
            if flag is not None and getattr(intent.obj, flag) is True:
                raise _forbidden()
            pk = getattr(intent.obj, registered.pk_field)
            accounts = await backend.resolve_accounts(session, [pk])
            # Fail closed: an account the backend does not report (e.g. keys of
            # another type) could be one holding ALL.
            if pk not in accounts or isinstance(accounts[pk], AllPermissions):
                raise _forbidden()
    if rules is None:
        return
    gains = await rules.gains(session, backend, registered, intent, added)
    if not covers(actor, frozenset(gains)):
        raise _forbidden()
