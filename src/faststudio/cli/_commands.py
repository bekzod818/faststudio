"""The CLI commands (ADR-0012). Each returns its exit code."""

from __future__ import annotations

import argparse
import inspect
import re
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Column
from sqlalchemy.exc import SQLAlchemyError

from faststudio._files import is_key
from faststudio._i18n import translate
from faststudio.admin import Admin
from faststudio.api._audit import AuditFailedError, cli_event, record_cli_event
from faststudio.api._audit import account_identity_in as _account_identity_in
from faststudio.api._permission_sync import (
    MAX_CODENAMES,
    PermissionSyncError,
    apply_sync,
    plan_sync,
)
from faststudio.api.write import refusal_error
from faststudio.auth.capabilities import AccountManager, UsernameAudit
from faststudio.auth.guard import WriteRefused
from faststudio.auth.validators import validate_password
from faststudio.cli._io import CliError, CliIO
from faststudio.query._files import key_stored_statement
from faststudio.schemas.contract import MAX_USERNAME_LENGTH, USERNAME_PATTERN
from faststudio.sessions import StoreUnavailable
from faststudio.storage import StorageUnavailable

_USERNAME = re.compile(USERNAME_PATTERN)
#: A storage's optional `keys()` (ADR-0023 §10).
_Keys = Callable[[], AsyncIterator[tuple[str, datetime]]]
#: `pruneaudit --older-than` upper bound (100 years; larger values overflow dates).
MAX_PRUNE_DAYS = 36_500


def _accounts(admin: Admin) -> AccountManager:
    accounts = admin._capabilities.accounts
    if accounts is None:
        msg = (
            "The auth backend has no `accounts` capability (BackendCapabilities.accounts), "
            "so it cannot manage accounts from the command line."
        )
        raise CliError(msg)
    return accounts


async def _record(admin: Admin, session: Any, command: str, **details: Any) -> None:  # noqa: ANN401
    """Record the command's event in its transaction; fail the command if that fails.

    Nothing is built (OS user, hostname) while the audit log is off.
    """
    if admin._audit_log is None:
        return
    try:
        await record_cli_event(session, admin._audit_log, cli_event(command, **details))
    except AuditFailedError as exc:
        msg = (
            f"The audit log could not record this command ({exc}); nothing was changed. "
            'Fix the audit table first (see docs/auth.md, "Audit log").'
        )
        raise CliError(msg) from None


def _accounts_model(admin: Admin) -> str | None:
    return _account_identity_in(admin._capabilities.account_guard, admin._registry)


def _check_username(username: str) -> str:
    if not username or username != username.strip():
        msg = "The username must not be empty or start or end with spaces."
        raise CliError(msg)
    if len(username) > MAX_USERNAME_LENGTH or not _USERNAME.fullmatch(username):
        msg = f"Use a username of at most {MAX_USERNAME_LENGTH} visible characters."
        raise CliError(msg)
    return username


def _read_new_password(io: CliIO, accounts: AccountManager, inputs: Sequence[str]) -> str:
    """Read a new password twice (never from argv or the environment) and validate it."""
    io.need_terminal("Reading a password")
    password = io.read_password("Password: ")
    if io.read_password("Password (again): ") != password:
        msg = "The passwords do not match."
        raise CliError(msg)
    problems = validate_password(password, accounts.password_validators, user_inputs=inputs)
    if problems:
        raise CliError("\n".join(problems))
    return password


def _parse_set(pairs: Sequence[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or not name:
            msg = f"--set expects FIELD=VALUE, got {pair!r}."
            raise CliError(msg, code=2)
        fields[name] = value
    return fields


async def create_admin(admin: Admin, args: argparse.Namespace, io: CliIO) -> int:
    """``createadmin``: an account with every permission."""
    accounts = _accounts(admin)
    fields = _parse_set(args.set)
    if args.username is None:
        io.need_terminal("Asking for the username (or pass --username)")
    raw = args.username if args.username is not None else io.read_line("Username: ").strip()
    username = _check_username(raw)
    async with admin._session_maker() as session:
        if await accounts.find_account(session, username) is not None:
            msg = f"An account named {username!r} already exists; use changepassword."
            raise CliError(msg)
        missing = [name for name in accounts.required_fields() if name not in fields]
        if missing and not io.is_tty():
            msg = f"Missing required value(s): {', '.join(missing)} (pass --set FIELD=VALUE)."
            raise CliError(msg)
        for name in missing:
            fields[name] = io.read_line(f"{name}: ").strip()
        password = _read_new_password(io, accounts, [username, *fields.values()])
        try:
            account_id = await accounts.create_admin(
                session, username=username, password=password, fields=fields
            )
        except ValueError as exc:
            raise CliError(str(exc)) from None
        await _record(
            admin,
            session,
            "createadmin",
            effect="created",
            model=_accounts_model(admin),
            key=account_id,
            subject_id=account_id,
            subject_label=username,
        )
        await session.commit()
    io.write(f"Created admin {username!r} (id {account_id}).")
    return 0


async def change_password(admin: Admin, args: argparse.Namespace, io: CliIO) -> int:
    """``changepassword USERNAME``: also signs the account out everywhere."""
    accounts = _accounts(admin)
    async with admin._session_maker() as session:
        account_id = await accounts.find_account(session, args.username)
        if account_id is None:
            msg = f"No account named {args.username!r}."
            raise CliError(msg)
        inputs = await accounts.user_inputs(session, account_id)
        password = _read_new_password(io, accounts, inputs)
        try:
            await accounts.set_password(session, account_id, password)
        except LookupError:
            msg = f"No account named {args.username!r}."
            raise CliError(msg) from None
        except WriteRefused as exc:  # not committed: the session rolls back
            # Checked and cleaned as over HTTP (ADR-0030 §2): no terminal escapes.
            refused = refusal_error(exc)
            msg = f"Password not changed: {translate(refused.message, 'en')}"
            raise CliError(msg) from None
        await _record(
            admin,
            session,
            "changepassword",
            model=_accounts_model(admin),
            key=account_id,
            subject_id=account_id,
            subject_label=args.username,
        )
        await session.commit()
    io.write(f"Password changed for {args.username!r}; their sessions are signed out.")
    return 0


def _listing(title: str, codenames: Sequence[str], io: CliIO) -> None:
    if codenames:
        io.write(f"{title} ({len(codenames)}):")
        for codename in codenames:
            io.write(f"  {codename}")


async def sync_permissions(admin: Admin, args: argparse.Namespace, io: CliIO) -> int:
    """``syncpermissions``: idempotent, in one transaction; prunes only when asked."""
    rules = admin._escalation
    if rules is None:
        msg = (
            "The auth backend declares no `permission_schema` (BackendCapabilities."
            "permission_schema), so there is no permission table to synchronize."
        )
        raise CliError(msg)
    async with admin._session_maker() as session, session.begin():
        plan = await plan_sync(session, rules, admin._registry)
        if len(plan.expected) > MAX_CODENAMES:
            io.error(
                f"Warning: {len(plan.expected)} codenames exceed {MAX_CODENAMES}, the most a "
                "permissions field can hold; some assignments will be read-only."
            )
        _listing("Missing", plan.missing, io)
        _listing("Renamed", plan.renamed, io)
        _listing("Stale (no registered model produces them)", plan.stale, io)
        _listing("Orphaned (stale, still granted)", plan.orphaned, io)
        if args.dry_run:
            io.write("Dry run: nothing was changed.")
            await session.rollback()
            return 0
        prune = bool(args.prune and plan.stale)
        if prune and not io.confirm(
            f"Delete {len(plan.stale)} stale permission(s) and their grants?", yes=args.yes
        ):
            io.error("Aborted: nothing was changed.")
            await session.rollback()
            return 1
        try:
            await apply_sync(session, rules, plan, prune=prune)
        except PermissionSyncError as exc:  # rolled back by session.begin()
            raise CliError(f"{exc} Nothing was changed.") from None
        if prune:  # deleting permissions removes grants: recorded (B7)
            await _record(
                admin,
                session,
                "syncpermissions",
                changes={"deleted": list(plan.stale)},
            )
    io.write(
        f"Created {len(plan.missing)}, renamed {len(plan.renamed)}"
        + (f", deleted {len(plan.stale)} stale" if prune else "")
        + " permission(s)."
    )
    return 0


async def check_users(admin: Admin, args: argparse.Namespace, io: CliIO) -> int:
    """``checkusers``: report (and with ``--fix`` repair) normalized-username drift."""
    audit: UsernameAudit | None = admin._capabilities.username_audit
    if audit is None:
        msg = (
            "The auth backend has no `username_audit` capability: it signs in by the "
            "username itself, so there is nothing to check."
        )
        raise CliError(msg)
    async with admin._session_maker() as session, session.begin():
        accounts = await audit.audit(session)
        by_key: Mapping[str, list[str]] = _group(
            (account.expected, account.account_id) for account in accounts
        )
        names = {account.account_id: account.username for account in accounts}
        colliding = {i for ids in by_key.values() if len(ids) > 1 for i in ids}
        drifted = [a.account_id for a in accounts if a.stored != a.expected]
        fixable = [i for i in drifted if i not in colliding]
        for key, ids in sorted(by_key.items()):
            if len(ids) > 1:
                listed = ", ".join(f"{names[i]!r} (id {i})" for i in ids)
                io.write(f"Collision on {key!r}: {listed}")
        for i in drifted:
            note = " (collides: fix by renaming)" if i in colliding else ""
            io.write(f"Stale normalized username: {names[i]!r} (id {i}){note}")
        fixed = 0
        if args.fix and fixable:
            if not io.confirm(f"Repair {len(fixable)} account(s)?", yes=args.yes):
                io.error("Aborted: nothing was changed.")
                await session.rollback()
                return 1
            await audit.fix(session, fixable)
            fixed = len(fixable)
            await _record(admin, session, "checkusers", changes={"repaired": fixable})
    remaining = len(colliding) + len(drifted) - fixed - len(colliding & set(drifted))
    if fixed:
        io.write(f"Repaired {fixed} account(s).")
    if remaining:
        io.error(f"{remaining} account(s) still need attention.")
        return 1
    io.write("All usernames are consistent.")
    return 0


async def prune_audit(admin: Admin, args: argparse.Namespace, io: CliIO) -> int:
    """``pruneaudit --older-than DAYS``: delete old audit events through the sink."""
    sink = admin._audit_log
    prune = getattr(sink, "prune", None)
    if sink is None or not inspect.iscoroutinefunction(prune):
        msg = (
            "The configured audit_log has no `prune(session, older_than)` method "
            "(faststudio.contrib.audit.DatabaseAuditSink has one)."
        )
        raise CliError(msg, code=2)
    days: int = args.older_than
    cutoff = _older_than(days)
    if not io.confirm(
        f"Delete audit events older than {days} day(s) (before {cutoff.isoformat()})?",
        yes=args.yes,
    ):
        io.error("Aborted: nothing was changed.")
        return 1
    async with admin._session_maker() as session, session.begin():
        deleted = await prune(session, cutoff)
        await _record(
            admin,
            session,
            "pruneaudit",
            changes={"older_than": cutoff.isoformat(), "deleted": deleted},
        )
    io.write(f"Deleted {deleted} audit event(s).")
    return 0


async def clear_sessions(admin: Admin, args: argparse.Namespace, io: CliIO) -> int:
    """``clearsessions``: delete expired server-side sessions through the store."""
    del args
    store = admin._session_store
    clear = getattr(store, "clear_expired", None)
    if store is None or not inspect.iscoroutinefunction(clear):
        msg = (
            "The configured session_store has no `clear_expired()` method "
            "(faststudio.contrib.sessions.DatabaseSessionStore has one)."
        )
        raise CliError(msg, code=2)
    try:
        deleted: int = await clear()
    except StoreUnavailable:
        msg = "The session store is unavailable; nothing was changed."
        raise CliError(msg) from None
    # Expired sessions are gone either way; the event is recorded afterwards,
    # in the admin's own transaction (the store has its own).
    async with admin._session_maker() as session, session.begin():
        await _record(admin, session, "clearsessions", changes={"deleted": deleted})
    io.write(f"Deleted {deleted} expired session(s).")
    return 0


def _older_than(days: int) -> datetime:
    if not 1 <= days <= MAX_PRUNE_DAYS:
        msg = f"--older-than must be between 1 and {MAX_PRUNE_DAYS} days."
        raise CliError(msg, code=2)
    return datetime.now(UTC) - timedelta(days=days)


def _upload_columns(admin: Admin) -> list[Column[Any]]:
    """Every upload column of the registered models, once per table and column."""
    columns: dict[tuple[str, str], Column[Any]] = {}
    for registered in admin._registry:
        for spec in registered.field_specs.values():
            if spec.upload is not None:
                column = spec.column
                columns.setdefault((str(column.table), column.name), column)
    return list(columns.values())


async def _unused(admin: Admin, keys: _Keys, cutoff: datetime) -> list[str]:
    """Return the stored keys older than `cutoff` no upload column holds (unscoped)."""
    columns = _upload_columns(admin)
    unused: list[str] = []
    try:
        async with admin._session_maker() as session:
            async for key, modified in keys():
                if modified >= cutoff or not is_key(key):
                    continue
                for column in columns:
                    if (await session.execute(key_stored_statement(column, key))).scalar_one():
                        break
                else:
                    unused.append(key)
    except StorageUnavailable:
        msg = "The storage is unavailable; nothing was changed."
        raise CliError(msg) from None
    return unused


async def prune_uploads(admin: Admin, args: argparse.Namespace, io: CliIO) -> int:
    """``pruneuploads --older-than DAYS``: delete old files no upload column references.

    The age (at least a day) outlives every upload token, so a file waiting to
    be saved is never deleted. Only registered models' upload columns count:
    a storage root must belong to one `Admin` (ADR-0023 §8).
    """
    storage = admin._storage
    if storage is None:
        msg = "No storage is configured (Admin(storage=...))."
        raise CliError(msg, code=2)
    keys = getattr(storage, "keys", None)
    if not callable(keys):
        msg = (
            "The configured storage has no `keys()` method "
            "(faststudio.storage.LocalStorage has one)."
        )
        raise CliError(msg, code=2)
    days: int = args.older_than
    cutoff = _older_than(days)
    unused = await _unused(admin, keys, cutoff)
    io.write(f"{len(unused)} unreferenced file(s) older than {days} day(s).")
    if args.dry_run:
        for key in unused:
            io.write(f"  {key}")
        return 0
    if not unused:
        return 0
    for key in unused:
        io.write(f"  {key}")
    if not io.confirm(f"Delete these {len(unused)} file(s)?", yes=args.yes):
        io.error("Aborted: nothing was changed.")
        return 1
    deleted = 0
    for key in unused:
        try:
            await storage.delete(key)
        except Exception as exc:  # reported per file; the others are still deleted
            io.error(f"Could not delete {key}: {type(exc).__name__}")
        else:
            deleted += 1
    io.write(f"Deleted {deleted} file(s).")
    try:
        async with admin._session_maker() as session, session.begin():
            await _record(
                admin,
                session,
                "pruneuploads",
                changes={"older_than": cutoff.isoformat(), "deleted": deleted},
            )
    except (CliError, SQLAlchemyError):
        msg = f"{deleted} file(s) were deleted, but the audit log could not record it."
        raise CliError(msg) from None
    return 0 if deleted == len(unused) else 1


def _group(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    grouped: defaultdict[str, list[str]] = defaultdict(list)
    for key, value in pairs:
        grouped[key].append(value)
    return dict(grouped)


COMMANDS: Mapping[str, Callable[[Admin, argparse.Namespace, CliIO], Coroutine[Any, Any, int]]] = {
    "createadmin": create_admin,
    "changepassword": change_password,
    "syncpermissions": sync_permissions,
    "checkusers": check_users,
    "pruneaudit": prune_audit,
    "clearsessions": clear_sessions,
    "pruneuploads": prune_uploads,
}
