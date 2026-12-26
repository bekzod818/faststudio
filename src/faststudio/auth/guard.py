"""Account-safety guard: a capability of auth backends (ADR-0009, public since ADR-0011).

The write API asks the backend's guard whether a write to the model that
stores its admins would lock someone out, before the write is flushed, and
again after the flush in the same transaction. A backend provides one through
`BackendCapabilities.account_guard`; `FlagAccountGuard` covers the common case
of boolean sign-in flags on the user row.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, assert_never, cast, get_args, runtime_checkable

from sqlalchemy import Column, ColumnElement, and_, select, true
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapper

from faststudio._i18n import Text
from faststudio.auth.backend import AuthenticatedUser
from faststudio.exceptions import ConfigurationError, FastStudioError
from faststudio.introspection._types import value_type
from faststudio.query._many import chunks

__all__ = [
    "AccountGuard",
    "FlagAccountGuard",
    "PostWriteCheck",
    "RefusalCode",
    "WriteAction",
    "WriteIntent",
    "WriteRefused",
]

WriteAction = Literal["create", "update", "delete"]
RefusalCode = Literal["self_lockout", "last_admin"]

_REFUSAL_CODES: tuple[RefusalCode, ...] = get_args(RefusalCode)

#: Runs after the write is flushed, before commit; raises `WriteRefused` to undo it.
PostWriteCheck = Callable[[], Awaitable[None]]


@dataclass(frozen=True, slots=True, kw_only=True)
class WriteIntent:
    """A pending write.

    Attributes:
        model: The registered model written to.
        obj: The loaded object (for creates: the new, not yet flushed object).
        action: ``"create"``, ``"update"`` or ``"delete"``.
        changes: The validated values sent (empty for deletes). Many-to-many
            fields appear as lists of target keys.

    """

    model: type[Any]
    obj: Any
    action: WriteAction
    changes: Mapping[str, object]


class WriteRefused(FastStudioError):  # noqa: N818 - a refusal, not an internal error
    """The guard refused a write; the API answers 409 with `code`.

    `message` is shown to the admin and must not contain stored values.
    """

    def __init__(self, code: RefusalCode, message: str) -> None:
        """Create a refusal with a contract error code and a safe message.

        Raises:
            ValueError: `code` is not a `RefusalCode` (ADR-0030 §2).

        """
        if _refusal_code(code) is None:
            msg = f"WriteRefused code must be a RefusalCode ({', '.join(_REFUSAL_CODES)})."
            raise ValueError(msg)
        super().__init__(code)
        self.code: RefusalCode = code
        self.message = message


def _refusal_code(value: object) -> RefusalCode | None:
    """Return `value` as the `RefusalCode` it equals, or None.

    A `str` subclass compares by its text, and the code returned is FastStudio's
    own. The API checks codes again where it maps a refusal: a subclass may
    skip `WriteRefused.__init__` (ADR-0030 §2).
    """
    if isinstance(value, str):
        text = str.__str__(value)
        for code in _REFUSAL_CODES:
            if text == code:
                return code
    return None


#: `protected_accounts(session, account_ids)`, the optional member of `AccountGuard`.
_ProtectedAccounts = Callable[[AsyncSession, Collection[str]], Awaitable[object]]


@runtime_checkable
class AccountGuard(Protocol):
    """Capability: protect the accounts that can sign in to the admin.

    Optional member (ADR-0031 §2), probed by FastStudio and not declared here,
    so guards written for 1.0 still satisfy this protocol::

        async def protected_accounts(
            self, session: AsyncSession, account_ids: Collection[str]
        ) -> Collection[str]: ...

    It returns the subset of `account_ids` (string primary keys, as in
    `AuthenticatedUser.id`) that is protected: FastStudio then refuses with
    ``409 protected_account`` any change to those accounts (their row, their
    many-to-many links from either side, their deletion, setting their
    password) and, while signed in as one, changing its own password and
    signing out everywhere. FastStudio calls it once per check, with every id
    the request touches, never once per row. Without it no account is
    protected. It must be a coroutine function (else ``ConfigurationError``
    at startup); an exception, or a result that is not a collection of
    ``str``, fails the request with ``500``. See `FlagAccountGuard(protected=)`.
    """

    def guards(self, model: type[Any]) -> bool:
        """Return True if writes to `model` must be checked."""
        ...

    def check_model(self, model: type[Any]) -> None:
        """Raise `ConfigurationError` at `register()` if `model` would bypass the guard.

        For example another class mapped to the table that holds the accounts.
        """
        ...

    def protected_fields(self, model: type[Any]) -> tuple[str, ...]:
        """Return the fields of a guarded model an admin cannot change on their own record."""
        ...

    def admin_flag(self, model: type[Any]) -> str | None:
        """Return the superuser-like flag of a guarded model, if it has one.

        Only a user holding `ALL` may change it (ADR-0011 §6).
        """
        ...

    def secret_fields(self, model: type[Any]) -> tuple[str, ...]:
        """Return fields of a guarded model that must never be shown (e.g. hashes).

        Registering the model fails unless they are all in `exclude`.
        """
        ...

    async def before_write(
        self, session: AsyncSession, user: AuthenticatedUser, intent: WriteIntent
    ) -> PostWriteCheck | None:
        """Check a write before it is applied, in the request's transaction.

        Raise `WriteRefused` to refuse it outright. To check the outcome (for
        example the number of remaining admins), lock what the check reads and
        return a callable that runs after the flush, in the same transaction.
        """
        ...


class FlagAccountGuard:
    """An `AccountGuard` for user rows that may sign in when boolean flags are true.

    An admin is a row whose every flag is true; permissions granted by groups
    do not count. The guard refuses writes that would make the signed-in admin
    lose their own access (`self_lockout`) and writes that leave no active
    admin (`last_admin`), including under concurrent requests.

    `protected` (ADR-0031 §2) marks protected accounts: a synchronous
    predicate on the account row, called by `protected_accounts` on rows it
    loads with one ``WHERE pk IN (...)`` query (one per 500 ids). It must not
    do I/O or trigger lazy loads. ``None`` (the default) protects nobody.

    Example::

        FlagAccountGuard(User, "id", ("is_active", "is_superuser"), admin_flag="is_superuser")
    """

    def __init__(
        self,
        model: type[Any],
        pk_field: str,
        flags: Sequence[str],
        *,
        admin_flag: str | None = None,
        secret_fields: Sequence[str] = (),
        protected: Callable[[Any], bool] | None = None,
    ) -> None:
        """Validate the model, its primary key and the flag columns.

        Raises:
            ConfigurationError: if `model` is not mapped, `pk_field` is not its
                single-column primary key, or a flag is not a column of it; or
                if `protected` is not a synchronous callable, or is given for a
                primary key that is not an integer, UUID or string column.

        """
        candidate = cast("object", model)
        mapper: object = (
            sa_inspect(candidate, raiseerr=False) if isinstance(candidate, type) else None
        )
        if not isinstance(mapper, Mapper):
            msg = f"FlagAccountGuard: {model!r} is not a mapped SQLAlchemy class."
            raise ConfigurationError(msg)
        keys = [mapper.get_property_by_column(column).key for column in mapper.primary_key]
        if keys != [pk_field]:
            msg = f"FlagAccountGuard: {pk_field!r} is not the primary key of {model.__name__}."
            raise ConfigurationError(msg)
        columns = set(mapper.columns.keys())
        for flag in (*flags, *([admin_flag] if admin_flag else []), *secret_fields):
            if flag not in columns:
                msg = f"FlagAccountGuard: {flag!r} is not a column of {model.__name__}."
                raise ConfigurationError(msg)
        self._model: type[Any] = model
        self._mapper: Mapper[Any] = mapper
        self._pk_field: str = pk_field
        self._flags: tuple[str, ...] = tuple(flags)
        self._admin_flag: str | None = admin_flag
        self._secret_fields: tuple[str, ...] = tuple(secret_fields)
        self._protected: Callable[[Any], bool] | None = None
        self._parse_id: Callable[[str], object] = str
        if protected is not None:
            candidate_predicate: object = protected  # untyped callers
            if not callable(candidate_predicate) or isinstance(candidate_predicate, type):
                msg = "FlagAccountGuard: protected must be a callable taking the account row."
                raise ConfigurationError(msg)
            if inspect.iscoroutinefunction(candidate_predicate):
                msg = (
                    "FlagAccountGuard: protected must be a synchronous predicate; for a rule "
                    "that needs queries, implement AccountGuard.protected_accounts instead."
                )
                raise ConfigurationError(msg)
            parser = _ID_PARSERS.get(value_type(cast("Column[Any]", mapper.primary_key[0])))
            if parser is None:
                msg = (
                    "FlagAccountGuard: protected needs an integer, UUID or string primary key "
                    f"on {model.__name__}."
                )
                raise ConfigurationError(msg)
            self._protected = protected
            self._parse_id = parser

    def _active_admin(self) -> ColumnElement[bool]:
        """Return the SQL condition for rows that may sign in (every flag is true)."""
        conditions = [getattr(self._model, flag).is_(True) for flag in self._flags]
        return and_(true(), *conditions)

    def guards(self, model: type[Any]) -> bool:
        """Return True for the user model and mapped subclasses of it."""
        mapper = sa_inspect(model, raiseerr=False)
        return isinstance(mapper, Mapper) and mapper.isa(self._mapper)

    def protected_fields(self, model: type[Any]) -> tuple[str, ...]:
        """Return the sign-in flags: an admin cannot change them on their own record."""
        del model
        return self._flags

    def admin_flag(self, model: type[Any]) -> str | None:
        """Return the superuser-like flag for guarded models."""
        return self._admin_flag if self.guards(model) else None

    def secret_fields(self, model: type[Any]) -> tuple[str, ...]:
        """Return the secret columns for guarded models (none otherwise)."""
        return self._secret_fields if self.guards(model) else ()

    def check_model(self, model: type[Any]) -> None:
        """Refuse other mappings of the user table: their writes could not be checked."""
        mapper = sa_inspect(model, raiseerr=False)
        if not isinstance(mapper, Mapper) or mapper.isa(self._mapper):
            return
        if set(mapper.tables) & set(self._mapper.tables):
            msg = (
                f"{model.__name__} maps a table of {self._model.__name__}, the model that "
                f"holds the admin accounts. Register {self._model.__name__} (or a subclass "
                "of it) instead, so that writes to admin accounts are checked (ADR-0009)."
            )
            raise ConfigurationError(msg)

    async def protected_accounts(
        self, session: AsyncSession, account_ids: Collection[str]
    ) -> Collection[str]:
        """Return the ids in `account_ids` whose row the `protected` predicate accepts.

        Loads the rows with ``WHERE pk IN (...)`` (one query per 500 ids) and
        calls the predicate on each. Nothing is read without a predicate. The
        ids come back as they were asked for: every id that parses to the key
        of an accepted row (``"A0..."`` and ``"a0..."`` name the same UUID).

        Raises:
            ValueError: an id that is not a key of the model, or a loaded row
                whose key matches none of the ids (FastStudio fails the
                request closed).

        """
        predicate = self._protected
        if predicate is None or not account_ids:
            return frozenset()
        asked: dict[object, set[str]] = {}
        for account in account_ids:
            asked.setdefault(self._parse_id(account), set()).add(account)
        pk = getattr(self._model, self._pk_field)
        found: set[str] = set()
        for chunk in chunks(list(asked)):
            rows = (await session.scalars(select(self._model).where(pk.in_(chunk)))).all()
            for obj in rows:
                if predicate(obj):
                    found.update(self._asked_ids(asked, getattr(obj, self._pk_field)))
        return frozenset(found)

    @staticmethod
    def _asked_ids(asked: dict[object, set[str]], key: object) -> set[str]:
        """Return the asked ids of a loaded row's key; refuse a row none of them names.

        A database comparing keys loosely (a case-insensitive collation) can
        load a row whose key equals no parsed id: never read as unprotected.
        """
        ids = asked.get(key)
        if ids is None:
            msg = "A loaded account matches none of the ids asked for."
            raise ValueError(msg)
        return ids

    async def before_write(
        self, session: AsyncSession, user: AuthenticatedUser, intent: WriteIntent
    ) -> PostWriteCheck | None:
        """Refuse self-lockout; check the last active admin after the write (ADR-0009)."""
        obj = intent.obj
        if intent.action == "create":
            return None  # a new account never removes an admin
        own = str(getattr(obj, self._pk_field)) == user.id
        if intent.action == "delete":
            if own:
                raise WriteRefused("self_lockout", Text("guard.delete_self"))
            may_remove_admin = True
        elif intent.action == "update":
            sent = [flag for flag in self._flags if flag in intent.changes]
            if own and any(intent.changes[flag] != getattr(obj, flag) for flag in sent):
                raise WriteRefused("self_lockout", Text("guard.own_status"))
            may_remove_admin = any(intent.changes[flag] is not True for flag in sent)
        else:  # an action this guard does not know: refuse (fail closed)
            assert_never(intent.action)
        # Decided from the request, never from `obj`: it was loaded before any lock,
        # so a concurrent write may already have made it an active admin.
        if not may_remove_admin:
            return None
        pk = getattr(self._model, self._pk_field)
        # Lock every active admin in a fixed order before writing, so concurrent
        # removals serialize instead of each seeing the other admin still there.
        # (FOR UPDATE is omitted on SQLite, where the flush takes the write lock.)
        await session.execute(select(pk).where(self._active_admin()).order_by(pk).with_for_update())

        async def check_remaining() -> None:
            # A locking read sees the latest committed rows. A plain read would use
            # the transaction's earlier snapshot under MySQL REPEATABLE READ.
            statement = select(pk).where(self._active_admin()).limit(1).with_for_update()
            if (await session.scalars(statement)).first() is None:
                raise WriteRefused("last_admin", Text("error.last_admin"))

        return check_remaining


def _parse_int_id(raw: str) -> int:
    """Parse an integer account id in its `str()` form ("7", "-7"); refuse anything else."""
    try:
        value = int(raw) if raw.isascii() else None
    except ValueError:
        value = None
    if value is None or str(value) != raw:
        msg = "Not an account id of this model."
        raise ValueError(msg)
    return value


def _parse_uuid_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        msg = "Not an account id of this model."
        raise ValueError(msg) from None


#: How `FlagAccountGuard.protected_accounts` turns account ids back into keys.
_ID_PARSERS: dict[str, Callable[[str], object]] = {
    "integer": _parse_int_id,
    "uuid": _parse_uuid_id,
    "string": str,
    "text": str,
}


def _protected_probe(guard: AccountGuard | None) -> _ProtectedAccounts | None:
    """Return the guard's `protected_accounts`, or None when it can protect nobody.

    Validated at startup (`Admin`): a coroutine function or absent. A
    `FlagAccountGuard` without a predicate (and without an override of the
    member) protects nobody, so its callers skip the reads it would need.
    """
    if guard is None:
        return None
    probe: _ProtectedAccounts | None = getattr(guard, "protected_accounts", None)
    if (
        isinstance(guard, FlagAccountGuard)
        and guard._protected is None
        and type(guard).protected_accounts is FlagAccountGuard.protected_accounts
    ):
        return None
    return probe
