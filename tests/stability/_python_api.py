"""Python API pins (ADR-0029 §1.1 and §5, plan v1.0 §2.1, M67).

Four tables, all built from the public names: every module in
``tests.unit.test_package.FROZEN_MODULES`` plus ``faststudio.__all__``.

``python_signatures``
    One entry per public object, keyed by where it is **defined**
    (``__module__`` and ``__qualname__`` for classes and functions; the module
    that assigns it for constants and aliases, found by following the
    ``from ... import`` chain in the source). ``aliases`` lists every other
    public path of the same object; ``public`` says whether the defining path
    is itself one of them. ``kind`` is one of ``class``, ``dataclass``,
    ``protocol``, ``exception``, ``function``, ``constant``, ``type_alias``
    and ``literal_alias``.

    - Functions and methods: each parameter's name, kind and default, whether
      it is ``async`` (and an async generator).
    - Classes: ``init`` (the ``__init__`` signature when a FastStudio class
      in the MRO defines one, else ``null``), ``new`` when FastStudio defines
      ``__new__``, the public methods, properties, classmethods and
      staticmethods (``members``) and the public class attributes with their
      defaults (``attributes``; for ``ModelAdmin`` these are the options).
      The MRO is walked while classes come from ``faststudio``; anything
      inherited from ``object``, ``Exception`` or the ``Protocol`` machinery
      is skipped. Of the dunders only those hosts call are kept (``__call__``,
      ``__len__``, ``__init_subclass__``, ...).
    - Dataclasses: their public fields in order, with ``kw_only``, ``init``,
      ``has_default`` and the default (or ``default_factory``), and
      ``frozen``/``slots``. A superset of ``V0_5_SIGNATURES``. A dataclass
      with a hand-written ``__init__`` (``Theme``) also records ``init``.
    - Protocols: only ``kind`` here; their members are in
      ``python_protocols``.
    - Constants: the value, normalised. ``faststudio.__version__`` changes
      every release, so only its type is pinned.
    - Type aliases: the right-hand side as written in the source.

``python_protocols``
    For each public ``Protocol``: whether it is ``runtime_checkable``, and its
    members split into ``required`` and ``optional``.

    **Optional-member rule.** FastStudio never declares an optional member on
    the Protocol: a ``runtime_checkable`` ``isinstance`` check, and mypy,
    would then demand it. So *every member declared in the Protocol body is
    required*. Optional members are ones FastStudio looks up with
    ``getattr(obj, "name", default)`` and documents in the Protocol's
    docstring or the docs (ADR-0011; plan v0.3 "Evolution rule"):
    ``AuditSink.record_unknown_usernames`` and ``prune``,
    ``SessionStore.clear_expired``, ``Storage.keys``,
    ``AccountGuard.protected_accounts`` (ADR-0031 §2) and
    ``AuthBackend.faststudio_capabilities``. The last one opts a backend in
    to the capability Protocols: each is an optional field of
    ``BackendCapabilities`` with a ``None``/``False`` default, and FastStudio
    checks the value with ``isinstance``. Because optional members are not
    visible on the Protocol, they are listed in ``_OPTIONAL_MEMBERS`` below;
    the table records each with what happens when it is absent, how it is
    detected, where it is documented and the signature of FastStudio's own
    implementation. ``test_python_api.py`` checks that every listed member is
    really undeclared, looked up with ``getattr`` in ``src/`` and documented.
    It also ratchets the list: every attribute lookup by name in ``src/``
    (``getattr``, ``hasattr``, ``inspect.getattr_static``, ``vars(x).get``,
    ``name in vars(x)``) must be an optional member or appear, with its reason, in
    ``_NON_PROTOCOL_LOOKUPS``, so a new optional member fails until reviewed.
    A computed lookup (``<store, m>``) whose names come from a FastStudio
    tuple also has that tuple pinned in ``_LOOKUP_FEEDS``, so a name added to
    the tuple is noticed too.

    **Probe optional members with ``getattr`` or ``hasattr`` only.** The
    ratchet reads those calls (and the ``vars()``/``__dict__`` forms above);
    it does not see ``try: obj.name`` / ``except AttributeError``, ``"name" in
    dir(obj)``, or a lookup through a helper that takes the name as data from
    elsewhere. An optional member probed that way would escape the review this
    ratchet exists for (M67 final review, nit 21).

``python_exceptions``
    For each public exception class (a public name subclassing
    ``BaseException``), its MRO up to ``BaseException`` as qualified names.

``python_literals``
    Every ``Literal`` reachable from the public surface, with its sorted
    values, keyed by where it appears: the public ``Literal`` aliases
    (``faststudio.auth.guard.WriteAction``), dataclass fields and class
    attributes (``faststudio.dashboard.Chart.kind``), parameters
    (``...WriteRefused.__init__(code)``) and return values
    (``...f -> return``). Annotations are resolved with
    ``typing.get_type_hints`` (``TYPE_CHECKING`` imports included), so
    Literals nested in ``Optional``, unions, ``ClassVar`` and generics are
    found. ``aliases`` names the Literal aliases the annotation's source text
    refers to; ``exported`` says whether an alias key is a public name.

Stability across Python 3.11-3.14 and the lowest/current dependencies:

- **Defaults and values** are normalised (``normalise``): ``None``, bools,
  ints, finite floats and strings stay as they are; tuples become lists;
  ``list``, ``set``, ``frozenset``, ``dict`` and ``MappingProxyType`` are
  wrapped (``{"frozenset": [...]}``) so that mutable defaults stay visible;
  enum members, classes and functions become ``"<enum E.NAME>"``,
  ``"<class mod.Name>"``, ``"<function mod.name>"``; an object that is
  itself a public constant becomes ``"<constant path>"``; an instance of a
  FastStudio class becomes ``{"instance": "mod.Name", "state": {...}}`` with
  its public dataclass fields or public instance attributes (``__slots__``
  when it has no ``__dict__``), normalised the same way (so
  ``MinimumLengthValidator(12)`` in ``DEFAULT_VALIDATORS`` pins the 12),
  plus the read-only properties ``_STATE_PROPERTIES`` lists
  (``CommonPasswordValidator.passwords``, rendered as its size and a SHA-256
  digest); an instance of any other class becomes ``"<TypeName instance>"``.
  A callable FastStudio instance (``__call__``), and a public constant that
  is callable without being a function, partial or wrapper (a bound method),
  fail the collector: neither has a signature to pin. No ``repr`` with a
  memory address.
- **Wrapped callables** (``functools.wraps``, ``lru_cache``, ``partial``)
  are functions: they get the signature ``inspect.signature`` reports.
- **Annotations** are included only when they are the literal source text,
  i.e. the defining module uses ``from __future__ import annotations``.
  Typing objects are never rendered with ``repr``: their text differs
  between versions. Types are pinned by ``mypy --strict`` and the compat
  snapshots, not by this table; it pins names, kinds, order and defaults.
"""

from __future__ import annotations

import ast
import dataclasses
import datetime
import decimal
import enum
import functools
import hashlib
import importlib
import importlib.util
import inspect
import math
import sys
import types
import typing
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Literal, get_args, get_origin

from tests.unit.test_package import FROZEN_MODULES

#: The top-level package: its ``__all__`` is public too.
TOP_LEVEL = "faststudio"

#: Public values that change every release: only their type is pinned.
VOLATILE_VALUES = frozenset({"faststudio.__version__"})

#: The dunders hosts use directly; every other dunder is machinery.
KEPT_DUNDERS = frozenset(
    {
        "__call__",
        "__len__",
        "__iter__",
        "__aiter__",
        "__contains__",
        "__getitem__",
        "__bool__",
        "__enter__",
        "__exit__",
        "__aenter__",
        "__aexit__",
        "__init_subclass__",
    }
)

#: Optional Protocol members (see the module docstring): Protocol -> member ->
#: what FastStudio does without it, how it detects it, where it is documented
#: (a Python path whose docstring names it, or a file under docs/), and
#: FastStudio's own implementation.
_OPTIONAL_MEMBERS: dict[str, dict[str, dict[str, str]]] = {
    "faststudio.auth.backend.AuthBackend": {
        "faststudio_capabilities": {
            "when_absent": "BackendCapabilities(): no capability (v0.1 behaviour)",
            "detected_by": "getattr(backend, 'faststudio_capabilities', None)",
            "documented_in": "faststudio.auth.capabilities",
            "reference": "faststudio.auth.model_backend.ModelUserBackend.faststudio_capabilities",
        },
    },
    "faststudio.auth.guard.AccountGuard": {
        "protected_accounts": {
            "when_absent": "no account is protected (ADR-0031 §2)",
            "detected_by": (
                "getattr(guard, 'protected_accounts', None), must be async: anything else "
                "under the name fails startup (ConfigurationError)"
            ),
            "documented_in": "faststudio.auth.guard.AccountGuard",
            "reference": "faststudio.auth.guard.FlagAccountGuard.protected_accounts",
        },
    },
    "faststudio.audit.AuditSink": {
        "prune": {
            "when_absent": "faststudio pruneaudit exits 2",
            "detected_by": "getattr(sink, 'prune', None), must be async",
            "documented_in": "faststudio.audit.AuditSink",
            "reference": "faststudio.contrib.audit.sink.DatabaseAuditSink.prune",
        },
        "record_unknown_usernames": {
            "when_absent": "False: unknown usernames of failed sign-ins are not stored",
            "detected_by": "getattr(sink, 'record_unknown_usernames', False) is True",
            "documented_in": "faststudio.audit.AuditSink",
            "reference": (
                "faststudio.contrib.audit.sink.DatabaseAuditSink.__init__(record_unknown_usernames)"
            ),
        },
    },
    "faststudio.sessions.SessionStore": {
        "clear_expired": {
            "when_absent": "faststudio clearsessions exits 2",
            "detected_by": "getattr(store, 'clear_expired', None), must be async",
            "documented_in": "docs/configuration.md",
            "reference": "faststudio.contrib.sessions.store.DatabaseSessionStore.clear_expired",
        },
    },
    "faststudio.storage.Storage": {
        "keys": {
            "when_absent": "faststudio pruneuploads exits 2",
            "detected_by": "getattr(storage, 'keys', None), must be callable",
            "documented_in": "faststudio.storage.Storage",
            "reference": "faststudio.storage.LocalStorage.keys",
        },
    },
}

#: Every other attribute lookup by name in ``src/faststudio`` (``getattr``,
#: ``hasattr``, ``inspect.getattr_static``, ``vars(x).get``/``x.__dict__.get``
#: and ``name in vars(x)``), by module: the literal name, or ``<object, name expression>``
#: for a computed name, with why it is not an optional Protocol member. A test
#: requires the lookups in ``src/`` to be exactly these plus the
#: ``_OPTIONAL_MEMBERS``, so a new optional member cannot appear unreviewed.
_NON_PROTOCOL_LOOKUPS: dict[str, dict[str, str]] = {
    "faststudio.api._action_links": {
        "_ordered_values": (
            "SQLAlchemy 2.0 DML internal: `ordered_values()` SET pairs (2.1 keeps them in "
            "`_values`), read by the custom-action link watch (ADR-0031 §2)"
        ),
    },
    "faststudio._sync_engine": {
        "<connection._dbapi.info, name>": "DBAPI connection info proxied by the sync wrapper",
        "<cursor, method>": "DBAPI cursor methods proxied by the sync wrapper",
        "<dbapi_connection, name>": "DBAPI connection attributes proxied by the sync wrapper",
        "<error, name>": "DBAPI exception attributes copied by the sync wrapper",
        "<self._dbapi, name>": "driver connection methods called by the sync wrapper",
        "<target(), name>": "proxied attributes of a weakly referenced engine or pool",
        "OptionEngine": "SQLAlchemy internal, probed (ADR-0027 §4)",
        "__closure__": "the host pool creator's closure (ADR-0027)",
        "__code__": "the host pool creator's code object (ADR-0027)",
        "_creator": "SQLAlchemy pool internal (ADR-0027)",
        "_has_events": (
            "SQLAlchemy Engine property, read statically to check that the host's "
            "event listeners are forwarded (ADR-0027)"
        ),
        "_max_overflow": "SQLAlchemy pool internal (ADR-0027)",
        "_proxied": "SQLAlchemy engine internal (ADR-0027)",
        "_retrieve_proxy_for_target": "SQLAlchemy AsyncEngine internal (ADR-0027)",
        "await_": "SQLAlchemy 2.1 name of the concurrency helper (absent on 2.0)",
        "await_only": "SQLAlchemy 2.0 name of the concurrency helper (removed in 2.2)",
        "cell_contents": "closure cell of the host pool creator (ADR-0027)",
        "co_freevars": "the host pool creator's free variables (ADR-0027)",
        "connection_characteristics": "SQLAlchemy dialect attribute",
        "in_greenlet": (
            "SQLAlchemy private concurrency helper, resolved defensively so that a "
            "release without it cannot break `import faststudio` (ADR-0027 §4)"
        ),
        "info": "the driver connection's `info` (psycopg), proxied by the sync wrapper",
        "lastrowid": "DBAPI cursor attribute, optional in PEP 249",
        "logging_name": "SQLAlchemy pool attribute",
        "parent": "SQLAlchemy event dispatch internal",
        "register_at_fork": "os function, absent on Windows",
        "supports_statement_cache": (
            "SQLAlchemy dialect flag, read from the host's dialect class itself "
            "(SQLAlchemy does not inherit it)"
        ),
    },
    "faststudio.actions": {
        "<entry, SPEC_ATTRIBUTE>": "the @action marker on a host function",
        "__name__": "the host function's name",
    },
    "faststudio.admin": {
        "<backend, name>": (
            "required AuthBackend methods, and the removed 0.1.1 guard methods, "
            "refused or warned about"
        ),
        "<limiter, m>": "required RateLimiter methods (isinstance-checked Protocol)",
        "<route, _ADMIN_ATTR>": "FastStudio's own marker on its routes",
        "<storage, name>": "required Storage methods (isinstance-checked Protocol)",
        "<store, m>": "required SessionStore methods (isinstance-checked Protocol)",
        "<value, method>": "required members of the capability Protocols",
        "__module__": "the host class's module, for messages",
        "__qualname__": "the host class's name, for messages",
        "app": "Starlette app wrappers while finding the router",
        "router": "Starlette app wrappers while finding the router",
        "routes": "Starlette router while finding FastStudio's routes",
    },
    "faststudio.api._audit": {"<obj, name>": "host model column values"},
    "faststudio.api._authz": {"<request.state, _VIEWABLE_KEY>": "FastStudio's request state"},
    "faststudio.api._db_errors": {
        "args": "DBAPI exception attribute",
        "pgcode": "psycopg2 exception attribute",
        "sqlite_errorcode": "sqlite3 exception attribute (Python 3.11+)",
        "sqlstate": "psycopg 3 and asyncpg exception attribute",
    },
    "faststudio.api._escalation": {
        "<intent.obj, flag>": "host user model flag columns",
        "<intent.obj, registered.pk_field>": "host model primary key",
        "<intent.obj, self.codename_attr>": "host permission model column",
        "<schema, kind>": "PermissionSchema fields",
    },
    "faststudio.api._export": {
        "<obj, spec.name>": "host model column values",
        "_writer": "openpyxl write-only sheet internal",
        "out": "openpyxl writer internal",
    },
    "faststudio.api._lifecycle": {"<obj, name>": "host model upload columns"},
    "faststudio.api._records": {"<obj, registered.pk_field>": "host model primary key"},
    "faststudio.api._scope": {"<request.state, _STATE_KEY>": "FastStudio's request state"},
    "faststudio.api._serialize": {
        "<obj, field>": "host model column values",
        "<obj, name>": "host model column values",
        "<row, name>": "host model column values",
        "name": "SQLAlchemy model or table name",
        "table": "SQLAlchemy column table",
    },
    "faststudio.api.actions": {
        "<o, registered.pk_field>": "host model primary key",
        "<obj, registered.pk_field>": "host model primary key",
        "message": (
            "ActionRefused.message, read with a default: a host subclass may skip "
            "ActionRefused.__init__ (ADR-0030 §2, H6)"
        ),
    },
    "faststudio.api.models": {
        "<obj, parent.pk_field>": "host model primary key",
        "<obj, registered.pk_field>": "host model primary key",
        "<obj, target.pk_field>": "host model primary key",
    },
    "faststudio.api.passwords": {"<obj, registered.pk_field>": "host model primary key"},
    "faststudio.api.uploads": {
        "<obj, field>": "host model upload column",
        "aclose": (
            "closes the async iterator a host `Storage.open()` returned, when it has "
            "`aclose` (async generators do): AsyncGenerator API, not a Storage member"
        ),
    },
    "faststudio.api.write": {
        "<obj, name>": "host model column values",
        "<obj, registered.pk_field>": "host model primary key",
        "code": (
            "WriteRefused.code, read with a default: a host subclass may skip "
            "WriteRefused.__init__ (ADR-0030 §2, H5)"
        ),
        "message": (
            "WriteRefused.message, read with a default: a host subclass may skip "
            "WriteRefused.__init__ (ADR-0030 §2, H5)"
        ),
        "name": "SQLAlchemy table name",
    },
    "faststudio.audit": {"table": "SQLAlchemy column table"},
    "faststudio.auth.backend": {"<self, name>": "AuthenticatedUser's own fields, validated"},
    "faststudio.auth.guard": {
        "<obj, flag>": "host user model flag columns",
        "<obj, self._pk_field>": "host user model primary key",
        "<self._model, flag>": "host user model flag columns",
        "<self._model, self._pk_field>": "host user model primary key",
    },
    "faststudio.auth.model_backend": {
        "<row, f>": "host user model columns",
        "<row, flag>": "host user model flag columns",
        "<row, name>": "host user model columns",
        "<row, self._password_field>": "host user model password column",
        "<row, self._pk_field>": "host user model primary key",
        "<row, self._token_field>": "host user model session token column",
        "<row, self._username_field>": "host user model username column",
        "<rows[0], self._password_field>": "host user model password column",
        "<rows[0], self._pk_field>": "host user model primary key",
        "<self._model, self._username_field>": "host user model username column",
        "faststudio": "FastStudio's app state",
        "length": "SQLAlchemy column type length",
        "unique": "SQLAlchemy constraint attribute",
    },
    "faststudio.auth.permissions": {
        "<admin_class, flag>": "ModelAdmin options",
        "<request.state, _ADMIN_KEY>": "FastStudio's request state",
        "<request.state, _STATE_KEY>": "FastStudio's request state",
        "faststudio": "FastStudio's app state",
    },
    "faststudio.cli._app": {"<target, part>": "the dotted path of `--app`"},
    "faststudio.contrib.audit.models": {
        "metadata": "the host declarative base",
        "registry": "the host declarative base",
    },
    "faststudio.contrib.audit.sink": {"rowcount": "SQLAlchemy result attribute"},
    "faststudio.contrib.auth.backend": {"faststudio": "FastStudio's app state"},
    "faststudio.contrib.auth.models": {
        "metadata": "the host declarative base",
        "registry": "the host declarative base",
    },
    "faststudio.contrib.redis._client": {
        "RedisCluster": (
            "redis-py asyncio class, looked up defensively (present in every redis>=5)"
        ),
        "execute_command": "redis-py client method",
    },
    "faststudio.contrib.sessions.models": {
        "metadata": "the host declarative base",
        "registry": "the host declarative base",
    },
    "faststudio.contrib.sessions.store": {"rowcount": "SQLAlchemy result attribute"},
    "faststudio.contrib._labels": {
        "_contrib_labels": "FastStudio's own marker on the contrib admin factory classes",
        "_labels_derived": "FastStudio's own marker on the contrib admin factory classes",
        "column_labels": "ModelAdmin option, set on the factory class or by the host",
    },
    "faststudio._deprecation": {
        "<cls, old>": "a deprecated ModelAdmin option on the host's admin class (ADR-0029 §2)",
        "<klass, old>": "a deprecated ModelAdmin option set on a class of the host's admin MRO",
        "<klass, rename.new>": "its new name, set on a class of the host's admin MRO",
        "<importlib.import_module(path), attr>": "the replacement a deprecated alias points at",
    },
    "faststudio.fields": {
        "<self, name>": "FieldAdapter's own fields, validated",
        "timezone": "SQLAlchemy DateTime attribute",
    },
    "faststudio.introspection._columns": {
        "<base, hook>": "SQLAlchemy type value hooks",
        "<cls, hook>": "SQLAlchemy type value hooks",
        "<declared, name>": "SQLAlchemy type attributes",
        "<loaded, name>": "SQLAlchemy type attributes",
        "_variant_mapping": "SQLAlchemy type internal",
        "c": "SQLAlchemy table columns",
        "driver": "SQLAlchemy dialect attribute",
        "length": "SQLAlchemy column type length",
        "name": "SQLAlchemy dialect or class name",
    },
    "faststudio.introspection._fields": {
        "length": "SQLAlchemy column type length",
        "table": "SQLAlchemy column table",
    },
    "faststudio.query._list": {"<registered.model, name>": "host model attributes"},
    "faststudio.query._params": {"name": "SQLAlchemy table name"},
    "faststudio.query._write": {
        "<mapper.class_, relationship.key>": "host model relationships",
        "<obj, mapper.get_property_by_column(column).key>": "host model column values",
    },
    "faststudio.registry": {
        "<self.cls, hook>": "ModelAdmin permission hooks",
        "<klass, option>": "ModelAdmin options set on a class of the host's admin MRO",
        "<self.cls, option>": "ModelAdmin options",
        "__name__": "the host function's name",
        "columns": "SQLAlchemy column property",
        "length": "SQLAlchemy column type length",
        "model": "ModelAdmin.model",
        "name": "SQLAlchemy table name",
    },
    "faststudio.schemas._dynamic": {"<self, name>": "the submitted fields of a write schema"},
    "faststudio.storage": {
        "O_BINARY": "os flag, Windows only",
        "O_DIRECTORY": "os flag, absent on Windows",
        "O_NOFOLLOW": "os flag, absent on Windows",
        "O_NONBLOCK": "os flag, absent on Windows",
        "set_blocking": "os function, absent on Windows before Python 3.12",
    },
    "faststudio.theme": {"<os, flag>": "os flags, platform dependent"},
}


#: The names behind each computed lookup of ``_NON_PROTOCOL_LOOKUPS`` whose names come
#: from FastStudio itself, by module: the lookup -> the feeding expression as written
#: (a constant, a literal tuple, ``CONSTANT.items()``, or ``function(parameter=...)``
#: for the arguments of every call in the module) -> the names it holds. A test
#: rebuilds this from the source, so a name added to a feeding tuple, a new
#: feed, or a new computed lookup fed by a constant fails until reviewed here.
#: Lookups whose names come from host data (columns, keys) have no entry.
_LOOKUP_FEEDS: dict[str, dict[str, dict[str, tuple[str, ...]]]] = {
    "faststudio._sync_engine": {
        "<cursor, method>": {
            "_fetch(method=...)": ("fetchall", "fetchmany", "fetchone"),
            "_run(method=...)": ("execute", "executemany"),
        },
    },
    "faststudio.actions": {
        "<entry, SPEC_ATTRIBUTE>": {
            "SPEC_ATTRIBUTE": ("__faststudio_action__",),
        },
    },
    "faststudio.admin": {
        "<backend, name>": {
            "('authenticate', 'get_user')": ("authenticate", "get_user"),
            "_LEGACY_GUARD_METHODS": ("before_write", "check_model", "guards"),
        },
        "<limiter, m>": {
            "('hit', 'reset')": ("hit", "reset"),
        },
        "<route, _ADMIN_ATTR>": {
            "_ADMIN_ATTR": ("_faststudio_admin",),
        },
        "<storage, name>": {
            "('save', 'open', 'delete')": ("delete", "open", "save"),
        },
        "<store, m>": {
            "_STORE_METHODS": ("create", "get", "revoke", "revoke_account", "touch"),
        },
        "<value, method>": {
            "_check_protocol(coroutines=...)": (
                "audit",
                "before_write",
                "check_password",
                "create_admin",
                "find_account",
                "fix",
                "resolve",
                "resolve_accounts",
                "rotate_session_token",
                "set_password",
                "user_inputs",
            ),
            "_check_protocol(sync=...)": (
                "admin_flag",
                "check_model",
                "guards",
                "protected_fields",
                "required_fields",
                "secret_fields",
            ),
        },
    },
    "faststudio.api._authz": {
        "<request.state, _VIEWABLE_KEY>": {
            "_VIEWABLE_KEY": ("faststudio_viewable",),
        },
    },
    "faststudio.api._escalation": {
        "<schema, kind>": {
            "_KINDS.items()": (
                "group_permissions",
                "group_users",
                "permission_groups",
                "permission_users",
                "user_groups",
                "user_permissions",
            ),
        },
    },
    "faststudio.api._scope": {
        "<request.state, _STATE_KEY>": {
            "_STATE_KEY": ("faststudio_scopes",),
        },
    },
    "faststudio.auth.backend": {
        "<self, name>": {
            "('id', 'username', 'auth_version')": ("auth_version", "id", "username"),
        },
    },
    "faststudio.auth.permissions": {
        "<request.state, _ADMIN_KEY>": {
            "_ADMIN_KEY": ("faststudio_admin",),
        },
        "<request.state, _STATE_KEY>": {
            "_STATE_KEY": ("faststudio_permissions",),
        },
    },
    "faststudio.fields": {
        "<self, name>": {
            "('max_length', 'min_value', 'max_value')": ("max_length", "max_value", "min_value"),
            "('to_python', 'to_wire')": ("to_python", "to_wire"),
        },
    },
    "faststudio.introspection._columns": {
        "<base, hook>": {
            "_VALUE_HOOKS": (
                "bind_expression",
                "bind_processor",
                "column_expression",
                "process_bind_param",
                "process_result_value",
                "result_processor",
            ),
        },
        "<cls, hook>": {
            "_VALUE_HOOKS": (
                "bind_expression",
                "bind_processor",
                "column_expression",
                "process_bind_param",
                "process_result_value",
                "result_processor",
            ),
        },
    },
    "faststudio.registry": {
        "<klass, option>": {
            "_overridden(option=...)": ("page_size",),
        },
        "<self.cls, hook>": {
            "PERMISSION_HOOKS": (
                "has_create_permission",
                "has_delete_permission",
                "has_edit_permission",
                "has_view_permission",
                "visible_rows",
            ),
        },
        "<self.cls, option>": {
            "option(option=...)": (
                "actions",
                "audit_redact",
                "can_create",
                "can_delete",
                "can_edit",
                "can_export",
                "choice_labels",
                "column_labels",
                "exclude",
                "export_fields",
                "extra_permissions",
                "help_texts",
                "icon",
                "identity",
                "list_display",
                "list_filter",
                "many_to_many",
                "many_to_many_limits",
                "name",
                "name_plural",
                "ordering",
                "page_size",
                "readonly_fields",
                "related",
                "search_fields",
                "uploads",
                "widgets",
            ),
        },
    },
    "faststudio.theme": {
        "<os, flag>": {
            "('O_NONBLOCK', 'O_NOCTTY', 'O_CLOEXEC', 'O_BINARY')": (
                "O_BINARY",
                "O_CLOEXEC",
                "O_NOCTTY",
                "O_NONBLOCK",
            ),
        },
    },
}


_PARAMETER_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: "positional-only",
    inspect.Parameter.POSITIONAL_OR_KEYWORD: "positional-or-keyword",
    inspect.Parameter.VAR_POSITIONAL: "*args",
    inspect.Parameter.KEYWORD_ONLY: "keyword-only",
    inspect.Parameter.VAR_KEYWORD: "**kwargs",
}

#: Classes whose members are machinery, never FastStudio's API.
_FOREIGN_BASES = (object, BaseException, typing.Protocol, typing.Generic)


# ---------------------------------------------------------------- public names


def public_paths() -> dict[str, object]:
    """Every public path (``module.name``) and its object."""
    modules: dict[str, list[str]] = {**FROZEN_MODULES}
    modules[TOP_LEVEL] = list(importlib.import_module(TOP_LEVEL).__all__)
    paths: dict[str, object] = {}
    for module_name, names in modules.items():
        module = importlib.import_module(module_name)
        for name in names:
            paths[f"{module_name}.{name}"] = getattr(module, name)
    return paths


@functools.cache
def _module_ast(module_name: str) -> ast.Module:
    module = importlib.import_module(module_name)
    path = Path(str(module.__file__))
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _assignment(module_name: str, name: str) -> ast.Assign | ast.AnnAssign | None:
    """The top-level statement of `module_name` that assigns `name`, if any."""
    for node in _module_ast(module_name).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            return node
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            return node
    return None


def _defines(module_name: str, name: str) -> bool:
    """Whether `module_name` assigns `name`, or defines it with ``def`` or ``class``."""
    definitions = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    return _assignment(module_name, name) is not None or any(
        isinstance(node, definitions) and node.name == name
        for node in _module_ast(module_name).body
    )


def _imported_from(module_name: str, name: str) -> tuple[str, str] | None:
    """Where `module_name` imports `name` from: (module, original name)."""
    package = importlib.import_module(module_name).__package__ or module_name
    for node in ast.walk(_module_ast(module_name)):
        if not isinstance(node, ast.ImportFrom):
            continue
        for alias in node.names:
            if (alias.asname or alias.name) == name:
                source = importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), package
                )
                return source, alias.name
    return None


def defining_path(module_name: str, name: str, obj: object) -> str:
    """The path where `obj`, public as ``module_name.name``, is defined."""
    module = getattr(obj, "__module__", None)
    qualname = getattr(obj, "__qualname__", None)
    if (
        isinstance(module, str)
        and isinstance(qualname, str)
        and module in sys.modules
        and getattr(sys.modules[module], qualname, None) is obj
    ):
        return f"{module}.{qualname}"
    seen: set[tuple[str, str]] = set()
    while (module_name, name) not in seen:
        seen.add((module_name, name))
        if _defines(module_name, name):
            return f"{module_name}.{name}"
        source = _imported_from(module_name, name)
        if source is None:
            break
        module_name, name = source
    msg = f"cannot find where {module_name}.{name} is defined"
    raise LookupError(msg)


def _split(path: str) -> tuple[str, str]:
    module_name, _, name = path.rpartition(".")
    return module_name, name


def canonical_objects() -> dict[str, tuple[object, list[str]]]:
    """Defining path -> (object, every public path of it), each object once."""
    found: dict[str, tuple[object, list[str]]] = {}
    for path, obj in public_paths().items():
        defined = defining_path(*_split(path), obj)
        found.setdefault(defined, (obj, []))[1].append(path)
    return found


@functools.cache
def _public_constants() -> dict[int, str]:
    """id -> defining path of public constants that are objects (not plain values)."""
    constants: dict[int, str] = {}
    for path, (obj, _) in canonical_objects().items():
        if not isinstance(obj, type | types.FunctionType | str | int | float | tuple | type(None)):
            constants[id(obj)] = path
    return constants


# ---------------------------------------------------------------- normaliser


def _sort_key(value: object) -> str:
    return f"{type(value).__name__}:{value!r}"


def _normalise_container(value: object) -> object:
    """Containers; `NotImplemented` when `value` is not one."""
    if type(value) is tuple:
        return [normalise(item) for item in value]
    if type(value) in (list, set, frozenset):
        items = [normalise(item) for item in typing.cast("typing.Iterable[object]", value)]
        if type(value) is not list:
            items.sort(key=_sort_key)
        return {type(value).__name__: items}
    if type(value) in (dict, types.MappingProxyType):
        mapping = typing.cast("Mapping[object, object]", value)
        if all(isinstance(key, str) for key in mapping):
            kind = "mappingproxy" if type(value) is types.MappingProxyType else "dict"
            return {kind: {str(key): normalise(item) for key, item in mapping.items()}}
        return f"<{type(value).__name__} of {len(mapping)} items>"
    return NotImplemented


def _tag(value: object) -> str | None:
    """A stable tag for enum members, classes, functions and bytes; None otherwise."""
    if isinstance(value, enum.Enum):
        return f"<enum {type(value).__qualname__}.{value.name}>"
    if isinstance(value, type):
        return f"<class {value.__module__}.{value.__qualname__}>"
    if isinstance(value, types.FunctionType | types.BuiltinFunctionType | types.MethodType):
        return f"<function {_function_name(value)}>"
    if isinstance(value, bytes | datetime.timedelta | decimal.Decimal):
        return f"<{type(value).__name__} {value!s}>"
    return None


def _function_name(function: Callable[..., object]) -> str:
    """``module.name``; a name from the module's ``__all__`` when it has one.

    ``getpass.getpass`` is ``unix_getpass`` or ``win_getpass`` depending on
    the platform: the name in ``getpass.__all__`` is the same everywhere.
    """
    module_name = getattr(function, "__module__", None) or "builtins"
    module = sys.modules.get(module_name)
    exported = sorted(getattr(module, "__all__", ()))
    names = [name for name in exported if getattr(module, name, None) is function]
    return f"{module_name}.{names[0] if names else function.__qualname__}"


def normalise(value: object) -> object:
    """Render a default or a constant as JSON data that is stable across versions."""
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, float) and type(value) is float:
        return value if math.isfinite(value) else f"<float {value}>"
    tag = _tag(value)
    if tag is not None:
        return tag
    container = _normalise_container(value)
    if container is not NotImplemented:
        return container
    constant = _public_constants().get(id(value))
    if constant is not None:
        return f"<constant {constant}>"
    return _instance(value) or _opaque(value)


def _opaque(value: object) -> str:
    return f"<{type(value).__qualname__} instance>"


#: Instances being rendered, so that a reference cycle ends in an opaque tag.
_RENDERING: set[int] = set()


#: Public state a FastStudio class keeps behind a read-only property instead of
#: an attribute: class path -> property names. Rendered with the attributes.
_STATE_PROPERTIES: dict[str, tuple[str, ...]] = {
    # The folded list it refuses (finding 42); `_own` is private.
    "faststudio.auth.validators.CommonPasswordValidator": ("passwords",),
}
#: A set of strings larger than this is rendered as its size and a digest.
_DIGEST_OVER = 100


def _digest(value: object) -> object:
    """A large set of strings as its type, size and the SHA-256 of its sorted items.

    ``"<frozenset of 20000 str, sha256 ...>"``: any added, removed or changed
    item moves it, and the table stays readable. Other values are returned as
    they are.
    """
    if (
        isinstance(value, set | frozenset)
        and len(value) > _DIGEST_OVER
        and all(isinstance(item, str) for item in value)
    ):
        text = "\n".join(sorted(typing.cast("set[str]", value)))
        digest = hashlib.sha256(text.encode()).hexdigest()
        return f"<{type(value).__name__} of {len(value)} str, sha256 {digest}>"
    return value


def _slot_values(value: object) -> dict[str, object]:
    """The set ``__slots__`` of `value` along its MRO (an object without ``__dict__``)."""
    items: dict[str, object] = {}
    for klass in reversed(type(value).__mro__):
        slots = klass.__dict__.get("__slots__", ())
        for name in (slots,) if isinstance(slots, str) else slots:
            if name not in {"__dict__", "__weakref__"} and hasattr(value, name):
                items[name] = getattr(value, name)
    return items


def _instance(value: object) -> dict[str, object] | None:
    """An instance of a FastStudio class with its public state; None for other classes.

    The state is its public dataclass fields, or its public instance attributes
    (``vars()``, or the ``__slots__`` of an object without ``__dict__``,
    without ``_`` names), plus the properties of `_STATE_PROPERTIES`, each
    normalised like a default. A callable instance (``__call__``) raises
    `TypeError`: it behaves like a function, and its state says nothing about
    what it does.
    """
    cls = type(value)
    if not cls.__module__.startswith(TOP_LEVEL):
        return None
    if callable(value):
        msg = f"cannot pin a callable {cls.__qualname__} instance by its state"
        raise TypeError(msg)
    if id(value) in _RENDERING:
        return None
    if dataclasses.is_dataclass(value):
        items = {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    elif hasattr(value, "__dict__"):
        items = dict(vars(value))
    else:
        items = _slot_values(value)
    path = f"{cls.__module__}.{cls.__qualname__}"
    items |= {name: _digest(getattr(value, name)) for name in _STATE_PROPERTIES.get(path, ())}
    _RENDERING.add(id(value))
    try:
        state = {name: normalise(item) for name, item in items.items() if not name.startswith("_")}
    finally:
        _RENDERING.discard(id(value))
    return {"instance": path, "state": state}


# ---------------------------------------------------------------- signatures


def _annotation(annotation: object) -> dict[str, object]:
    """``{"annotation": text}`` when it is the source text, else nothing."""
    return {"annotation": annotation} if isinstance(annotation, str) else {}


def parameter_entry(parameter: inspect.Parameter) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": parameter.name,
        "kind": _PARAMETER_KINDS[parameter.kind],
        "has_default": parameter.default is not inspect.Parameter.empty,
    }
    if parameter.default is not inspect.Parameter.empty:
        entry["default"] = normalise(parameter.default)
    entry.update(_annotation(parameter.annotation))
    return entry


def callable_entry(function: Callable[..., object]) -> dict[str, object]:
    """Parameters, ``async`` and the return annotation of a function or method."""
    signature = inspect.signature(function)
    entry: dict[str, object] = {
        "async": inspect.iscoroutinefunction(function) or inspect.isasyncgenfunction(function),
        "parameters": [parameter_entry(p) for p in signature.parameters.values()],
    }
    if inspect.isasyncgenfunction(function):
        entry["generator"] = True
    if isinstance(signature.return_annotation, str):
        entry["returns"] = signature.return_annotation
    return entry


def _own_classes(cls: type) -> list[type]:
    """`cls` and its FastStudio bases, most derived first."""
    return [
        klass
        for klass in cls.__mro__
        if klass.__module__.startswith(TOP_LEVEL) and klass not in _FOREIGN_BASES
    ]


def _is_faststudio_function(value: object) -> bool:
    function = value.__func__ if isinstance(value, classmethod | staticmethod) else value
    return getattr(function, "__module__", "").startswith(TOP_LEVEL)


def is_function_like(value: object) -> bool:
    """A function, or a wrapper of one (``functools.wraps``, ``lru_cache``, ``partial``)."""
    return not isinstance(value, type) and (
        isinstance(value, types.FunctionType | functools.partial) or hasattr(value, "__wrapped__")
    )


def underlying_function(value: object) -> types.FunctionType | None:
    """The plain function behind a function-like value, if there is one."""
    while not isinstance(value, types.FunctionType):
        if isinstance(value, functools.partial):
            value = value.func
        elif hasattr(value, "__wrapped__"):
            value = value.__wrapped__
        else:
            return None
    return value


def member_entry(value: object) -> dict[str, object] | None:
    """A method, classmethod, staticmethod or property; None for other attributes."""
    if isinstance(value, classmethod | staticmethod):
        kind = "classmethod" if isinstance(value, classmethod) else "staticmethod"
        return {"kind": kind, **callable_entry(value.__func__)}
    if is_function_like(value):
        return {"kind": "method", **callable_entry(typing.cast("Callable[..., object]", value))}
    if isinstance(value, property):
        entry: dict[str, object] = {"kind": "property", "settable": value.fset is not None}
        if value.fget is not None:
            entry.update(_annotation(inspect.signature(value.fget).return_annotation))
        return entry
    if isinstance(value, functools.cached_property):
        entry = {"kind": "cached_property"}
        entry.update(_annotation(inspect.signature(value.func).return_annotation))
        return entry
    return None


def _is_public(name: str, value: object) -> bool:
    if name in KEPT_DUNDERS:
        return _is_faststudio_function(value)
    return not name.startswith("_")


def _field_names(cls: type) -> set[str]:
    return {f.name for f in dataclasses.fields(cls)} if dataclasses.is_dataclass(cls) else set()


def class_members(cls: type) -> tuple[dict[str, object], dict[str, object]]:
    """(members, attributes) that `cls` and its FastStudio bases define."""
    members: dict[str, object] = {}
    attributes: dict[str, object] = {}
    fields = _field_names(cls)
    for klass in reversed(_own_classes(cls)):
        owner = {} if klass is cls else {"defined_in": f"{klass.__module__}.{klass.__qualname__}"}
        annotations: dict[str, object] = vars(klass).get("__annotations__", {})
        for name, value in vars(klass).items():
            if not _is_public(name, value) or name in fields:
                continue
            member = member_entry(value)
            if member is not None:
                members[name] = {**member, **owner}
                attributes.pop(name, None)
            elif not callable(value) or isinstance(value, type):
                attributes[name] = {
                    "has_default": True,
                    "default": normalise(value),
                    **_annotation(annotations.get(name)),
                    **owner,
                }
        for name, annotation in annotations.items():
            if _is_public(name, None) and name not in fields and name not in vars(klass):
                attributes[name] = {"has_default": False, **_annotation(annotation), **owner}
    return members, attributes


def _own_dunder(cls: type, name: str) -> Callable[..., object] | None:
    for klass in _own_classes(cls):
        value = vars(klass).get(name)
        if value is not None and _is_faststudio_function(value):
            return typing.cast("Callable[..., object]", value)
    return None


def field_entry(field: dataclasses.Field[object]) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": field.name,
        "kw_only": bool(field.kw_only),
        "init": field.init,
        "has_default": field.default is not dataclasses.MISSING
        or field.default_factory is not dataclasses.MISSING,
    }
    if field.default is not dataclasses.MISSING:
        entry["default"] = normalise(field.default)
    if field.default_factory is not dataclasses.MISSING:
        entry["default_factory"] = normalise(field.default_factory)
    entry.update(_annotation(field.type))
    return entry


def is_protocol(cls: type) -> bool:
    return bool(getattr(cls, "_is_protocol", False)) and typing.Protocol in cls.__mro__


def class_kind(cls: type) -> str:
    if issubclass(cls, BaseException):
        return "exception"
    if is_protocol(cls):
        return "protocol"
    return "dataclass" if dataclasses.is_dataclass(cls) else "class"


def class_entry(cls: type) -> dict[str, object]:
    kind = class_kind(cls)
    entry: dict[str, object] = {"kind": kind}
    if kind == "protocol":
        entry["see"] = "python_protocols"
        return entry
    entry["bases"] = [f"{base.__module__}.{base.__qualname__}" for base in cls.__bases__]
    if getattr(cls, "__final__", False):
        entry["final"] = True
    members, attributes = class_members(cls)
    entry["members"] = members
    entry["attributes"] = attributes
    if kind == "dataclass":
        params = vars(cls)["__dataclass_params__"]
        entry["frozen"] = bool(params.frozen)
        entry["slots"] = "__slots__" in vars(cls)
        dataclass_fields = typing.cast(
            "tuple[dataclasses.Field[object], ...]", dataclasses.fields(cls)
        )
        entry["fields"] = [field_entry(f) for f in dataclass_fields if not f.name.startswith("_")]
        if params.init:  # the generated __init__ takes exactly the fields
            return entry
    init = _own_dunder(cls, "__init__")
    entry["init"] = None if init is None else callable_entry(init)
    new = _own_dunder(cls, "__new__")
    if new is not None:
        entry["new"] = callable_entry(new.__func__ if isinstance(new, staticmethod) else new)
    return entry


def _source_text(path: str) -> str:
    module_name, name = _split(path)
    node = _assignment(module_name, name)
    assert node is not None, path
    assert node.value is not None, path
    module = importlib.import_module(module_name)
    source = Path(str(module.__file__)).read_text(encoding="utf-8")
    text = ast.get_source_segment(source, node.value)
    assert text is not None, path
    return text


def is_literal(value: object) -> bool:
    return get_origin(value) is Literal


def value_entry(path: str, obj: object) -> dict[str, object]:
    """A constant or an alias."""
    if is_literal(obj):
        return {"kind": "literal_alias", "values": literal_values(obj)}
    if get_origin(obj) is not None or isinstance(obj, types.UnionType):
        return {"kind": "type_alias", "source": _source_text(path)}
    if callable(obj) and not isinstance(obj, type):
        # A bound method or a `__call__` instance: `object_entry` signs only
        # functions, partials and wrappers. Pinned as a "constant" it would
        # have no signature at all (M67 final review, minor 17).
        msg = f"{path}: a public callable that is not a function, partial or wrapper"
        raise TypeError(msg)
    entry: dict[str, object] = {"kind": "constant", "type": type(obj).__qualname__}
    if path in VOLATILE_VALUES:
        return entry
    if id(obj) in _public_constants():  # `normalise` would name the constant itself
        entry["value"] = _instance(obj) or _opaque(obj)
    else:
        entry["value"] = normalise(obj)
    return entry


def object_entry(path: str, obj: object) -> dict[str, object]:
    if isinstance(obj, type):
        return class_entry(obj)
    if is_function_like(obj):
        return {"kind": "function", **callable_entry(typing.cast("Callable[..., object]", obj))}
    return value_entry(path, obj)


def collect_signatures() -> dict[str, object]:
    table: dict[str, object] = {}
    for path, (obj, exported) in canonical_objects().items():
        table[path] = {
            **object_entry(path, obj),
            "public": path in exported,
            "aliases": sorted(p for p in exported if p != path),
        }
    return table


# ---------------------------------------------------------------- protocols


def protocol_members(cls: type) -> dict[str, object]:
    """Members declared in the Protocol body (and its Protocol bases)."""
    members: dict[str, object] = {}
    for klass in reversed(cls.__mro__):
        if klass in _FOREIGN_BASES or not is_protocol(klass):
            continue
        owner = {} if klass is cls else {"defined_in": f"{klass.__module__}.{klass.__qualname__}"}
        for name, value in vars(klass).items():
            if _is_public(name, value):
                member = member_entry(value)
                if member is None:
                    member = {"kind": "attribute", "has_default": True, "default": normalise(value)}
                members[name] = {**member, **owner}
        annotations: dict[str, object] = vars(klass).get("__annotations__", {})
        for name, annotation in annotations.items():
            if not name.startswith("_") and name not in members:
                members[name] = {"kind": "attribute", **_annotation(annotation), **owner}
    return members


def _resolve(path: str) -> object:
    """The object at a dotted path below an importable module."""
    parts = path.split(".")
    for cut in range(len(parts) - 1, 0, -1):
        try:
            value: object = importlib.import_module(".".join(parts[:cut]))
        except ModuleNotFoundError:
            continue
        for part in parts[cut:]:
            value = inspect.getattr_static(value, part)
        return value
    msg = f"cannot resolve {path}"
    raise LookupError(msg)


def reference_entry(reference: str) -> dict[str, object]:
    """The implementation at ``path`` or, for ``path(name)``, that parameter of it."""
    path, _, parameter = reference.removesuffix(")").partition("(")
    value = _resolve(path)
    if parameter:
        function = typing.cast("Callable[..., object]", value)
        return parameter_entry(inspect.signature(function).parameters[parameter])
    entry = member_entry(value)
    assert entry is not None, reference
    return entry


def optional_members(path: str) -> dict[str, object]:
    optional: dict[str, object] = {}
    for name, facts in _OPTIONAL_MEMBERS.get(path, {}).items():
        implementation = reference_entry(facts["reference"])
        optional[name] = {**facts, "implementation": implementation}
    if path == "faststudio.auth.backend.AuthBackend":
        from faststudio.auth.capabilities import BackendCapabilities  # noqa: PLC0415

        capabilities = typing.cast(
            "tuple[dataclasses.Field[object], ...]", dataclasses.fields(BackendCapabilities)
        )
        entry = typing.cast("dict[str, object]", optional["faststudio_capabilities"])
        entry["capabilities"] = {f.name: field_entry(f) for f in capabilities}
    return optional


def collect_protocols() -> dict[str, object]:
    table: dict[str, object] = {}
    for path, (obj, exported) in canonical_objects().items():
        if not (isinstance(obj, type) and is_protocol(obj)):
            continue
        table[path] = {
            "runtime_checkable": bool(getattr(obj, "_is_runtime_protocol", False)),
            "required": protocol_members(obj),
            "optional": optional_members(path),
            "aliases": sorted(p for p in exported if p != path),
        }
    return table


# ---------------------------------------------------------------- exceptions


def exception_mro(cls: type[BaseException]) -> list[str]:
    return [f"{k.__module__}.{k.__qualname__}" for k in cls.__mro__ if k is not object]


def collect_exceptions() -> dict[str, object]:
    table: dict[str, object] = {}
    for path, (obj, exported) in canonical_objects().items():
        if isinstance(obj, type) and issubclass(obj, BaseException):
            table[path] = {
                "mro": exception_mro(obj),
                "aliases": sorted(p for p in exported if p != path),
            }
    return table


# ---------------------------------------------------------------- literals


def literal_values(literal: object) -> list[object]:
    return sorted((normalise(v) for v in get_args(literal)), key=_sort_key)


def nested_literals(hint: object) -> Iterator[object]:
    """Every ``Literal`` inside a resolved type hint."""
    if is_literal(hint):
        yield hint
        return
    args: tuple[object, ...] = get_args(hint)
    for arg in args:
        if isinstance(arg, list | tuple):
            for item in typing.cast("list[object]", arg):
                yield from nested_literals(item)
        else:
            yield from nested_literals(arg)


@functools.cache
def type_namespace(module_name: str) -> dict[str, object]:
    """The module's globals plus its ``if TYPE_CHECKING:`` imports."""
    module = importlib.import_module(module_name)
    namespace = dict(vars(module))
    for node in _module_ast(module_name).body:
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        ):
            code = compile(ast.Module(body=node.body, type_ignores=[]), module_name, "exec")
            exec(code, namespace)  # the package's own import statements, run unguarded
    return namespace


def _hints(owner: object, module_name: str) -> dict[str, object]:
    return typing.get_type_hints(owner, globalns=type_namespace(module_name))


def _class_hints(klass: type) -> dict[str, object]:
    """Hints of the annotations `klass` itself declares (not its bases)."""
    shim = type(
        klass.__name__,
        (),
        {
            "__annotations__": dict(vars(klass).get("__annotations__", {})),
            "__module__": klass.__module__,
        },
    )
    return _hints(shim, klass.__module__)


def _alias_names(annotation: object, module_name: str) -> list[str]:
    """Literal aliases the annotation's source text names, as defining paths."""
    if not isinstance(annotation, str):
        return []
    namespace = type_namespace(module_name)
    aliases: set[str] = set()
    for node in ast.walk(ast.parse(annotation, mode="eval")):
        if isinstance(node, ast.Name) and is_literal(namespace.get(node.id)):
            aliases.add(defining_path(module_name, node.id, namespace[node.id]))
    return sorted(aliases)


def _record(
    table: dict[str, dict[str, object]],
    location: str,
    hint: object,
    annotation: object,
    module_name: str,
) -> None:
    values: list[object] = []
    for literal in nested_literals(hint):
        values.extend(v for v in literal_values(literal) if v not in values)
    if values:
        table[location] = {
            "values": sorted(values, key=_sort_key),
            "aliases": _alias_names(annotation, module_name),
        }


def _function_literals(
    table: dict[str, dict[str, object]], location: str, function: Callable[..., object]
) -> None:
    module_name = function.__module__
    hints = _hints(function, module_name)
    annotations = typing.cast("dict[str, object]", getattr(function, "__annotations__", {}))
    for name, hint in hints.items():
        where = f"{location} -> return" if name == "return" else f"{location}({name})"
        _record(table, where, hint, annotations.get(name), module_name)


def _own_init(cls: type) -> bool:
    """Whether `__init__` is written by hand (a dataclass's generated one has the fields)."""
    params = vars(cls).get("__dataclass_params__")
    return params is None or not params.init


def _class_literals(table: dict[str, dict[str, object]], path: str, cls: type) -> None:
    for klass in reversed(_own_classes(cls)):
        annotations: dict[str, object] = vars(klass).get("__annotations__", {})
        for name, hint in _class_hints(klass).items():
            if not name.startswith("_"):
                _record(table, f"{path}.{name}", hint, annotations.get(name), klass.__module__)
        for name, value in vars(klass).items():
            if not _is_public(name, value) and not (name == "__init__" and _own_init(klass)):
                continue
            function = value.__func__ if isinstance(value, classmethod | staticmethod) else value
            if isinstance(value, property):
                function = value.fget
            plain = underlying_function(function)
            if plain is not None and _is_faststudio_function(plain):
                _function_literals(table, f"{path}.{name}", plain)


def collect_literals() -> dict[str, object]:
    table: dict[str, dict[str, object]] = {}
    for path, (obj, _) in canonical_objects().items():
        if isinstance(obj, type):
            _class_literals(table, path, obj)
        elif (function := underlying_function(obj)) is not None:
            _function_literals(table, path, function)
        elif is_literal(obj):
            table[path] = {"values": literal_values(obj), "aliases": [], "exported": True}
    for entry in list(table.values()):
        for alias in typing.cast("list[str]", entry["aliases"]):
            if alias not in table:
                table[alias] = {
                    "values": literal_values(_resolve(alias)),
                    "aliases": [],
                    "exported": False,
                }
    return dict(table)


TABLES: dict[str, Callable[[], object]] = {
    "python_signatures": collect_signatures,
    "python_protocols": collect_protocols,
    "python_exceptions": collect_exceptions,
    "python_literals": collect_literals,
}
