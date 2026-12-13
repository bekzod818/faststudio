"""Deleting stored files after a write commits (ADR-0023 §7)."""

from __future__ import annotations

import logging
from collections.abc import Iterable

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio._files import is_key
from faststudio.query._files import key_stored_statement
from faststudio.registry import RegisteredModel
from faststudio.storage import Storage

logger = logging.getLogger("faststudio.api")

#: (field name, key) pairs of files a write may leave unreferenced.
Held = list[tuple[str, str]]


def held(registered: RegisteredModel, obj: object, names: Iterable[str] | None = None) -> Held:
    """Return the keys `obj` holds in its upload fields (all, or only `names`).

    Read before the change: hand-written values that are not keys are never
    returned, so they are never deleted.
    """
    wanted = None if names is None else frozenset(names)
    return [
        (name, value)
        for name, spec in registered.field_specs.items()
        if spec.upload is not None
        and (wanted is None or name in wanted)
        and is_key(value := getattr(obj, name, None))
    ]


async def release(
    session: AsyncSession, storage: Storage | None, registered: RegisteredModel, files: Held
) -> None:
    """After the commit, delete each file that no row of its column stores any more.

    The reference checks are unscoped (ADR-0014 point 7): a row the admin
    cannot see still keeps its file. They all run first, then the read
    transaction ends, so no connection is held while the storage deletes.
    Failures are logged, never raised: the write has committed, and
    `pruneuploads` collects what is left. When a check, or ending the read, fails,
    every file is kept.
    """
    if storage is None or not files:
        return
    unused: list[str] = []
    try:
        for name, key in files:
            column = registered.field_specs[name].column
            if not (await session.execute(key_stored_statement(column, key))).scalar_one():
                unused.append(key)
    except SQLAlchemyError as exc:
        logger.warning("Could not check a released file's references: %s", type(exc).__name__)
        unused = []
    finally:
        try:
            await session.rollback()  # read only; also clears a failed transaction
        except SQLAlchemyError as exc:
            logger.warning("Could not end a reference check: %s", type(exc).__name__)
            unused = []
    for key in unused:
        try:
            await storage.delete(key)
        except Exception as exc:  # any storage error: logged, never raised
            logger.warning("Could not delete a released file: %s", type(exc).__name__)
