"""The :class:`Admin` entry point."""

from __future__ import annotations

import functools
import inspect
import logging
import multiprocessing
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar, cast, overload

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapper, sessionmaker
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from faststudio._branding import build_branding
from faststudio._dashboard import Dashboard, validate_dashboard
from faststudio.api._app import create_admin_app, wrap_admin_app
from faststudio.api._context import AdminContext
from faststudio.api._escalation import EscalationRules
from faststudio.api._startup_sync import StartupPermissionSync
from faststudio.audit import AuditSink
from faststudio.auth.backend import AuthBackend
from faststudio.auth.capabilities import (
    AccountManager,
    BackendCapabilities,
    PermissionBackend,
    SessionRevocation,
    UsernameAudit,
)
from faststudio.auth.csrf import CsrfTokens
from faststudio.auth.guard import AccountGuard
from faststudio.auth.session import SessionManager, StoreTokens
from faststudio.auth.validators import PasswordValidator
from faststudio.config import (
    DEFAULT_MAX_EXPORT_ROWS,
    DEFAULT_MAX_LIST_OFFSET,
    Settings,
    resolve_settings,
)
from faststudio.dashboard import Chart, Metric, RecentRecords
from faststudio.exceptions import ConfigurationError
from faststudio.fields import FieldAdapter
from faststudio.i18n import LocalizedText
from faststudio.model_admin import ModelAdmin
from faststudio.registry import RegisteredModel, Registry, resolve_model_admin
from faststudio.security.headers import SecurityHeadersMiddleware
from faststudio.security.rate_limit import (
    CLIENT_MAX_ATTEMPTS,
    CLIENT_WINDOW_SECONDS,
    InMemoryRateLimiter,
    RateLimiter,
)
from faststudio.sessions import InMemorySessionStore, SessionStore
from faststudio.storage import Storage
from faststudio.theme import Theme

__all__ = ["Admin"]

_T = TypeVar("_T")
logger = logging.getLogger("faststudio")
_A = TypeVar("_A", bound=type[ModelAdmin])
_STATIC_DIR = Path(__file__).resolve().parent / "static"


#: Attribute on the admin's `Mount` route pointing back at its `Admin`, so
#: `faststudio --app main:app` can find it (lives exactly as long as the app).
_ADMIN_ATTR = "_faststudio_admin"


def _mounted_admins(app: FastAPI) -> list[Admin]:
    """Return the Admins mounted on `app` or its mounted sub-apps (private; for the CLI).

    Follows mounts and ASGI middleware wrappers (their ``app`` attribute);
    each application is visited once, so a mount cycle cannot loop.
    """
    found: dict[int, Admin] = {}
    seen: set[int] = set()
    pending: list[object] = [app]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        # An application has a router; Mount(routes=[...]) gives a bare Router.
        router = getattr(current, "router", None) or current
        wrapped = getattr(current, "app", None)  # e.g. CORSMiddleware(sub_app)
        if wrapped is not None and router is current:
            pending.append(wrapped)
        for route in getattr(router, "routes", ()):
            if not isinstance(route, Mount):
                continue
            admin = getattr(route, _ADMIN_ATTR, None)
            if isinstance(admin, Admin):
                found[id(admin)] = admin
            else:
                pending.append(route.app)  # e.g. app.mount("/api", sub_app)
    return sorted(found.values(), key=lambda admin: admin._settings.base_url)


class Admin:
    """A FastStudio admin site attached to a FastAPI application.

    All options are validated eagerly; misconfiguration raises
    :class:`~faststudio.ConfigurationError` at startup rather than at request
    time. The admin is mounted on ``app`` at ``base_url`` as an isolated
    sub-application (its own error handling and security headers; nothing is
    added to the host's OpenAPI schema).
    """

    def __init__(
        self,
        app: FastAPI,
        *,
        engine: AsyncEngine | Engine | None = None,
        session_maker: async_sessionmaker[Any] | sessionmaker[Any] | None = None,
        auth_backend: AuthBackend,
        secret_key: str | None = None,
        title: LocalizedText = "FastStudio",
        base_url: str = "/admin",
        session_max_age: int | timedelta = timedelta(hours=8),
        session_idle_timeout: int | timedelta | None = None,
        secure_cookies: bool = True,
        max_page_size: int = 100,
        max_list_offset: int = DEFAULT_MAX_LIST_OFFSET,
        rate_limiter: RateLimiter | None = None,
        client_rate_limiter: RateLimiter | None = None,
        show_powered_by: bool = True,
        sync_permissions_on_startup: bool = False,
        max_action_keys: int | None = None,
        max_export_rows: int = DEFAULT_MAX_EXPORT_ROWS,
        audit_log: AuditSink | None = None,
        session_store: SessionStore | None = None,
        field_adapters: Sequence[FieldAdapter] = (),
        storage: Storage | None = None,
        dashboard: Sequence[Metric | RecentRecords | Chart] = (),
        locales: Sequence[str] = ("en",),
        default_locale: str | None = None,
        theme: Theme | None = None,
        login_notice: LocalizedText | None = None,
        write_rate_limiter: RateLimiter | None = None,
        export_rate_limiter: RateLimiter | None = None,
    ) -> None:
        """Configure FastStudio for ``app``.

        Args:
            app: The host FastAPI application.
            engine: An ``AsyncEngine``, or a sync ``Engine`` (ADR-0027); FastStudio
                creates its own session factory. A sync engine runs behind an
                ``AsyncEngine`` of FastStudio's on worker threads. Its pool (and so
                its pool events, ``connect_args``, ``creator`` and size), dialect
                state (and so its dialect events), URL, ``echo``,
                ``hide_parameters``, query cache size and engine-level
                ``execution_options`` apply; checkouts are capped by the pool's
                size. Engine connection events (``begin``,
                ``before_cursor_execute``, ...) fire for FastStudio's queries
                too, and listeners receive their bound parameters (password
                hashes included): ``hide_parameters`` covers only SQLAlchemy's
                own logs and errors (see docs/sync-engines.md).
            session_maker: Alternatively, your own ``async_sessionmaker`` (used as
                it is) or sync ``sessionmaker`` (FastStudio's sessions then use
                its Session class, listeners and options over the same wrapper,
                with ``expire_on_commit=False``). Exactly one of ``engine`` and
                ``session_maker`` is required.
            auth_backend: Authenticates admins, e.g. ``ModelUserBackend(User)``.
            secret_key: Signs sessions and CSRF tokens. Defaults to the
                ``FASTSTUDIO_SECRET_KEY`` environment variable. Must be at least
                32 random characters.
            title: Title shown in the UI: a str, or a mapping of locale to
                text (`faststudio.i18n.LocalizedText`) that needs a text for
                ``default_locale`` or ``"en"``.
            base_url: Mount path, e.g. ``/admin``.
            session_max_age: Absolute session lifetime, as int seconds or a
                ``timedelta`` (at least 60 seconds).
            session_idle_timeout: Also end a session after this long without
                a request (int seconds or ``timedelta``, 60 seconds up to
                ``session_max_age``). ``None`` (the default) turns it off.
                Active sessions slide; the absolute lifetime still applies.
            secure_cookies: Set the ``Secure`` cookie flag. Disable only for
                plain-HTTP development on non-localhost hosts.
            max_page_size: Upper bound for list page sizes.
            max_list_offset: Lists and relation choices never skip this many
                rows or more: a page is reachable only while
                ``(page - 1) * page_size < max_list_offset``. Deep ``OFFSET``s
                scan every skipped row; raise it only if your database can
                afford that, otherwise narrow results with search, filters or
                sorting. 1 to 10 000 000.
            rate_limiter: Login and password-change throttling; defaults to `InMemoryRateLimiter()`
                (5 attempts per 15 minutes per client IP and username, and per
                client IP and matched account, per process). Keys are opaque
                strings.
            client_rate_limiter: The per-client budget across all usernames;
                defaults to `InMemoryRateLimiter(max_attempts=30,
                window_seconds=900)` (per process). Pass a shared limiter
                (``faststudio.contrib.redis.RedisRateLimiter``) with several
                workers or servers.
            sync_permissions_on_startup: Create missing permissions (as
                ``faststudio syncpermissions`` does, never deleting) on the
                first admin request. Needs a backend with a permission
                schema, such as `contrib.auth`.
            show_powered_by: Show the "Powered by FastStudio" footer.
            max_action_keys: Most records one action may select (ADR-0015).
                Default ``min(100, max_page_size)``; at most ``max_page_size``.
            max_export_rows: Most rows one export may hold (ADR-0022); 1 to
                1,000,000. A larger export is refused (``422 export_too_large``).
            audit_log: Records who changed what (ADR-0016), e.g.
                ``faststudio.contrib.audit.DatabaseAuditSink``. Data changes
                fail (``500``, rolled back) while the sink fails. ``None``
                (the default) records nothing.
            session_store: Keep sessions on the server (ADR-0017), e.g.
                ``faststudio.sessions.InMemorySessionStore()`` for one
                process or ``faststudio.contrib.sessions.DatabaseSessionStore``.
                Logout and password changes then end copies of a cookie too.
                Turning it on signs everyone out once. ``None`` (the default)
                keeps stateless signed cookies.
            field_adapters: `faststudio.fields.FieldAdapter`s mapping column
                types FastStudio does not know (or ``fields.TIME`` for
                ``Time`` columns) to built-in field types (ADR-0019).
            storage: Where files of ``ModelAdmin.uploads`` fields are kept,
                e.g. ``faststudio.storage.LocalStorage("/srv/uploads")``
                (ADR-0023). Needed by any model that declares uploads. A storage
                must belong to this admin alone.
            dashboard: Widgets on the home page (ADR-0024), at most 24, from
                ``faststudio.dashboard``: ``Metric``, ``RecentRecords`` and
                ``Chart``. Each is checked by the ``register()`` call of its
                model; a widget whose model is never registered is left out.
            locales: The UI and API languages (ADR-0025), from ``"en"``,
                ``"uz"`` (Uzbek, Latin script) and ``"ru"``, as a tuple such as
                ``("en", "ru")``. Each request uses the best match for its
                ``Accept-Language`` header; the SPA sends the language the user
                chose. With more than one locale, responses carry
                ``Vary: Accept-Language`` and ``Content-Language``.
            default_locale: The locale used when no configured locale matches;
                one of ``locales``. ``None`` (the default) means the first.
            theme: The admin's colors, logo, favicon and font, a
                `faststudio.theme.Theme` (ADR-0026). Its files are served at
                ``{base_url}/branding/``, public like login and the admin page.
                ``None`` (the default) keeps FastStudio's look.
            login_notice: Plain text shown above the sign-in form (ADR-0031 §1),
                such as demo credentials or "data resets every 30 minutes": a
                str, or a mapping of locale to text that needs a text for
                ``default_locale`` or ``"en"``. 1 to 500 characters each; line
                breaks are kept, other control and invisible formatting
                characters are refused. It is public (anyone who can load the
                sign-in page reads it): never put secrets in it. ``None`` (the
                default) shows nothing.
            write_rate_limiter: Counts writes per client (ADR-0031 §3): create,
                update, delete, actions (``delete_selected`` included),
                uploads and setting another account's password, all under one
                key ``write:<client>``. Any `RateLimiter`, e.g.
                ``InMemoryRateLimiter(max_attempts=60, window_seconds=60)``
                (per process) or a shared
                ``faststudio.contrib.redis.RedisRateLimiter``. The client is
                ``request.client.host`` (configure your proxy headers as for
                sign-in): IPv4 per address, IPv6 per /64, so clients behind one
                NAT share a budget, and requests without a client share one
                ``unknown`` bucket. Over the limit: ``429 rate_limited`` with
                ``Retry-After``; a limiter that cannot be reached: ``503``.
                Only signed-in requests that pass the CSRF check count.
                ``None`` (the default) limits nothing.
            export_rate_limiter: Counts exports per client the same way, under
                ``export:<client>``. ``None`` (the default) limits nothing.

        Raises:
            ConfigurationError: if any option is invalid.

        """
        self._app = _require_instance(
            app, FastAPI, f"app must be a FastAPI instance, got {type(app).__name__}."
        )
        self._session_maker = _resolve_session_maker(engine, session_maker)
        self._auth_backend = _validate_auth_backend(auth_backend)
        self._capabilities = _resolve_capabilities(self._auth_backend)
        self._escalation = EscalationRules.from_capabilities(self._capabilities)
        if self._capabilities.permissions is not None and self._escalation is None:
            logger.warning(
                "%s provides permissions but no permission_schema: grants edited in the "
                "admin (users, groups, permissions) are not checked by the escalation "
                "rules. Declare a PermissionSchema (ADR-0011).",
                type(auth_backend).__name__,
            )
        self._settings: Settings = resolve_settings(
            secret_key=secret_key,
            title=title,
            base_url=base_url,
            session_max_age=session_max_age,
            session_idle_timeout=session_idle_timeout,
            secure_cookies=secure_cookies,
            max_page_size=max_page_size,
            max_list_offset=max_list_offset,
            show_powered_by=show_powered_by,
            max_action_keys=max_action_keys,
            max_export_rows=max_export_rows,
            locales=locales,
            default_locale=default_locale,
            login_notice=login_notice,
        )

        self._field_adapters = _validate_field_adapters(field_adapters)
        #: Read by `register()` and the CLI (`pruneuploads`).
        self._storage = _validate_storage(storage)
        #: Read by `register()`; stored before the backend registers its own admins.
        self._dashboard = Dashboard(validate_dashboard(dashboard, self._settings.default_locale))
        self._registry = Registry()
        context = AdminContext(
            settings=self._settings,
            registry=self._registry,
            session_maker=self._session_maker,
            auth_backend=self._auth_backend,
            capabilities=self._capabilities,
            escalation=self._escalation,
            static_dir=_STATIC_DIR,
            sessions=SessionManager(
                self._settings.secret_key,
                max_age=_seconds(self._settings.session_max_age),
                idle_timeout=_seconds(self._settings.session_idle_timeout),
            ),
            csrf=CsrfTokens(self._settings.secret_key),
            rate_limiter=_validate_rate_limiter(rate_limiter, "rate_limiter"),
            client_rate_limiter=(
                InMemoryRateLimiter(
                    max_attempts=CLIENT_MAX_ATTEMPTS, window_seconds=CLIENT_WINDOW_SECONDS
                )
                if client_rate_limiter is None
                else _validate_rate_limiter(client_rate_limiter, "client_rate_limiter")
            ),
            write_rate_limiter=_optional_rate_limiter(write_rate_limiter, "write_rate_limiter"),
            export_rate_limiter=_optional_rate_limiter(export_rate_limiter, "export_rate_limiter"),
            audit_log=_validate_audit_log(audit_log),
            session_store=(store := _validate_session_store(session_store)),
            store_tokens=None if store is None else StoreTokens(self._settings.secret_key),
            storage=self._storage,
            dashboard=self._dashboard,
            branding=None if (valid := _validate_theme(theme)) is None else build_branding(valid),
        )
        #: Read by the CLI (`clearsessions`).
        self._session_store = store
        #: Read by the CLI (`pruneaudit` and the commands' own events).
        self._audit_log = context.audit_log
        self._sub_app = create_admin_app(context)
        base_url = self._settings.base_url
        app.router.routes.append(
            Route(
                base_url,
                SecurityHeadersMiddleware(
                    _TrailingSlashRedirect(),
                    locales=self._settings.locales,
                    default_locale=self._settings.default_locale,
                ),
                include_in_schema=False,
            )
        )
        mounted: ASGIApp = wrap_admin_app(self._sub_app, context)
        sync: object = sync_permissions_on_startup  # untyped callers
        if not isinstance(sync, bool):
            msg = "sync_permissions_on_startup must be a bool."
            raise ConfigurationError(msg)
        if sync:
            if self._escalation is None:
                msg = (
                    "sync_permissions_on_startup needs an auth backend with a permission "
                    "schema (BackendCapabilities.permission_schema), e.g. contrib.auth."
                )
                raise ConfigurationError(msg)
            mounted = StartupPermissionSync(
                mounted,
                rules=self._escalation,
                registry=self._registry,
                session_maker=self._session_maker,
            )
        # Built here, not with app.mount(), to tag this very route for the CLI.
        route = Mount(base_url, app=mounted, name="faststudio")
        setattr(route, _ADMIN_ATTR, self)
        app.router.routes.append(route)
        if self._capabilities.register_admins is not None:
            # The backend's own models (e.g. contrib.auth users and groups).
            self._capabilities.register_admins(self)

    def register(self, model_admin: _A) -> _A:
        """Validate and register a :class:`ModelAdmin` subclass.

        Usable as a class decorator. Returns the class unchanged.

        Raises:
            ConfigurationError: on unknown or misspelled options, unknown field
                names, search/filter fields of unsupported types, excluded fields
                used elsewhere, a composite primary key on an account model, a
                duplicate identity or model, or another mapping of the auth backend's user table,
                including sibling subclasses sharing that table (only the user
                model or a subclass is allowed; ADR-0009), or a dashboard widget of
                this model naming fields it cannot use (ADR-0024).

        """
        registered = resolve_model_admin(
            model_admin,
            max_page_size=self._settings.max_page_size,
            adapters=self._field_adapters,
            locales=self._settings.locales,
            default_locale=self._settings.default_locale,
            dialect_of=functools.partial(_dialect_name, self._session_maker),
        )
        guard = self._capabilities.account_guard
        if guard is not None:
            guard.check_model(registered.model)
            if len(registered.pk_fields) > 1 and guard.guards(registered.model):
                msg = (
                    f"{model_admin.__name__}: {registered.model.__name__} is an admin account "
                    "model with a composite primary key; accounts need a single-column key "
                    "(ADR-0009, ADR-0020)."
                )
                raise ConfigurationError(msg)
            exposed = [
                name for name in guard.secret_fields(registered.model) if name in registered.fields
            ]
            if exposed:
                msg = (
                    f"{model_admin.__name__}: {', '.join(exposed)} must be in `exclude`: the "
                    "auth backend marks them secret (e.g. password hashes)."
                )
                raise ConfigurationError(msg)
        if self._escalation is not None:
            self._escalation.check_model(registered)
        self._check_actions(registered)
        self._check_uploads(registered)
        widgets = self._dashboard.resolve(registered)
        self._registry.add(registered)
        self._dashboard.store(widgets)
        return model_admin

    def _check_actions(self, registered: RegisteredModel) -> None:
        """Refuse custom actions on account and permission models (ADR-0015 §8).

        Host code there would bypass the account guard (ADR-0009) and the
        escalation rules (ADR-0011); only `delete_selected` goes through both.
        """
        custom = [a.name for a in registered.actions.values() if a.function is not None]
        if custom and self._is_account_or_schema(registered):
            msg = (
                f"{registered.admin_class.__name__}: custom actions ({', '.join(custom)}) are "
                "not allowed on admin accounts, groups or permissions: they would bypass the "
                "account guard and the escalation rules. Only 'delete_selected' is."
            )
            raise ConfigurationError(msg)

    def _check_uploads(self, registered: RegisteredModel) -> None:
        """Require a storage for uploads; refuse them on account and permission models."""
        if not registered.uploads:
            return
        name = registered.admin_class.__name__
        if self._storage is None:
            msg = (
                f"{name}: uploads need Admin(storage=...), "
                "e.g. faststudio.storage.LocalStorage(root)."
            )
            raise ConfigurationError(msg)
        if self._is_account_or_schema(registered):
            msg = (
                f"{name}: uploads are not allowed on admin accounts, groups or permissions "
                "in this version."
            )
            raise ConfigurationError(msg)

    def _is_account_or_schema(self, registered: RegisteredModel) -> bool:
        """Whether the account guard or the permission schema covers this model."""
        guard = self._capabilities.account_guard
        if guard is not None and guard.guards(registered.model):
            return True
        return self._escalation is not None and (
            self._escalation.side_of(registered.model) is not None
        )

    @property
    def base_url(self) -> str:
        """Normalized mount path, without a trailing slash."""
        return self._settings.base_url

    @property
    def title(self) -> str:
        """Title shown in the UI, in ``default_locale`` (a mapping title is resolved)."""
        return self._settings.title


class _TrailingSlashRedirect:
    """Redirect `{base_url}` to `{base_url}/`, keeping the query string."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Per the ASGI spec `path` already includes any proxy `root_path`.
        target = f"{scope['path']}/"
        if scope.get("query_string"):
            target += "?" + scope["query_string"].decode("latin-1")
        await RedirectResponse(target, status_code=307)(scope, receive, send)


@overload
def _seconds(duration: timedelta) -> int: ...
@overload
def _seconds(duration: None) -> None: ...
def _seconds(duration: timedelta | None) -> int | None:
    return None if duration is None else int(duration.total_seconds())


def _require_instance(value: object, cls: type[_T], msg: str) -> _T:
    """Runtime type guard: static types are bypassed by untyped callers."""
    if not isinstance(value, cls):
        raise ConfigurationError(msg)
    return value


def _validate_auth_backend(backend: AuthBackend) -> AuthBackend:
    msg = (
        "auth_backend must be an instance implementing the AuthBackend protocol with "
        "async authenticate() and get_user() methods, e.g. ModelUserBackend(User)."
    )
    candidate = cast("object", backend)
    if isinstance(candidate, type) or not isinstance(candidate, AuthBackend):
        raise ConfigurationError(msg)
    if not all(
        inspect.iscoroutinefunction(getattr(backend, name)) for name in ("authenticate", "get_user")
    ):
        raise ConfigurationError(msg)
    return backend


#: 0.1.1's private guard protocol (ADR-0009); now `BackendCapabilities.account_guard`.
_LEGACY_GUARD_METHODS = ("guards", "before_write", "check_model")


def _resolve_capabilities(backend: AuthBackend) -> BackendCapabilities:
    """Validate the backend's optional `faststudio_capabilities` (ADR-0011 §1).

    Nothing else on the backend is inspected, except that a backend which still
    implements 0.1.1's private guard methods must migrate: silently ignoring
    them would drop its account guard (fail open).
    """
    capabilities: object = getattr(backend, "faststudio_capabilities", None)
    if capabilities is None:
        if all(callable(getattr(backend, name, None)) for name in _LEGACY_GUARD_METHODS):
            msg = (
                f"{type(backend).__name__} implements the 0.1.1 account guard methods "
                "(guards, before_write, check_model) but no faststudio_capabilities. "
                "Return BackendCapabilities(account_guard=...) from a "
                "faststudio_capabilities property; see FlagAccountGuard (ADR-0011)."
            )
            raise ConfigurationError(msg)
        return BackendCapabilities()
    legacy = [name for name in _LEGACY_GUARD_METHODS if callable(getattr(backend, name, None))]
    if legacy:
        # E.g. a subclass of ModelUserBackend overriding the removed 0.1.1 methods:
        # they are never called, the guard from faststudio_capabilities is.
        logger.warning(
            "%s defines %s, which FastStudio no longer calls (0.1.1 private guard "
            "protocol); the account guard comes from faststudio_capabilities (ADR-0011).",
            type(backend).__name__,
            ", ".join(legacy),
        )
    if not isinstance(capabilities, BackendCapabilities):
        msg = "faststudio_capabilities must be a faststudio.BackendCapabilities instance."
        raise ConfigurationError(msg)
    _check_protocol(
        capabilities.account_guard,
        AccountGuard,
        "account_guard",
        sync=("guards", "check_model", "protected_fields", "admin_flag", "secret_fields"),
        coroutines=("before_write",),
    )
    _check_protected_accounts(capabilities.account_guard)
    _check_protocol(
        capabilities.accounts,
        AccountManager,
        "accounts",
        sync=("required_fields",),
        coroutines=(
            "user_inputs",
            "check_password",
            "set_password",
            "find_account",
            "create_admin",
        ),
    )
    _check_protocol(
        capabilities.username_audit,
        UsernameAudit,
        "username_audit",
        sync=(),
        coroutines=("audit", "fix"),
    )
    _check_protocol(
        capabilities.session_revocation,
        SessionRevocation,
        "session_revocation",
        sync=(),
        coroutines=("rotate_session_token",),
    )
    if capabilities.accounts is not None:
        validators: object = capabilities.accounts.password_validators
        if isinstance(validators, str) or not (
            isinstance(validators, (list, tuple))
            and all(isinstance(v, PasswordValidator) for v in validators)
        ):
            msg = "AccountManager.password_validators must be a sequence of PasswordValidator."
            raise ConfigurationError(msg)
    endpoints: object = capabilities.password_endpoints
    if not isinstance(endpoints, bool):
        msg = "BackendCapabilities.password_endpoints must be a bool."
        raise ConfigurationError(msg)
    register: object = capabilities.register_admins
    if register is not None and not callable(register):
        msg = "BackendCapabilities.register_admins must be a callable taking the Admin."
        raise ConfigurationError(msg)
    if endpoints and (capabilities.accounts is None or capabilities.account_guard is None):
        msg = "BackendCapabilities.password_endpoints needs accounts and an account_guard."
        raise ConfigurationError(msg)
    _check_protocol(
        capabilities.permissions,
        PermissionBackend,
        "permissions",
        sync=(),
        coroutines=("resolve", "resolve_accounts"),
    )
    return capabilities


def _check_protocol(
    value: object,
    protocol: type,
    name: str,
    *,
    sync: tuple[str, ...],
    coroutines: tuple[str, ...],
) -> None:
    if value is None:
        return
    ok = (
        not isinstance(value, type)
        and isinstance(value, protocol)
        and all(callable(getattr(value, method)) for method in sync)
        and all(inspect.iscoroutinefunction(getattr(value, method)) for method in coroutines)
    )
    if not ok:
        methods = ", ".join([*sync, *(f"async {m}" for m in coroutines)])
        msg = f"BackendCapabilities.{name} must implement {protocol.__name__} ({methods})."
        raise ConfigurationError(msg)


_ABSENT = object()


def _check_protected_accounts(guard: AccountGuard | None) -> None:
    """Refuse an optional `protected_accounts` that is not a coroutine function (ADR-0031 §2).

    Unlike `AuditSink.prune` or `SessionStore.clear_expired`, anything else
    under this name is refused: ignoring it would leave accounts the host
    meant to protect unprotected.
    """
    if guard is None:
        return
    member = getattr(guard, "protected_accounts", _ABSENT)
    if member is not _ABSENT and not inspect.iscoroutinefunction(member):
        msg = (
            "BackendCapabilities.account_guard.protected_accounts must be an async method "
            "(async def protected_accounts(self, session, account_ids)), or absent."
        )
        raise ConfigurationError(msg)


def _validate_rate_limiter(limiter: RateLimiter | None, name: str) -> RateLimiter:
    if limiter is None:
        return InMemoryRateLimiter()
    candidate = cast("object", limiter)
    if (
        isinstance(candidate, type)
        or not isinstance(candidate, RateLimiter)
        or not all(inspect.iscoroutinefunction(getattr(limiter, m)) for m in ("hit", "reset"))
    ):
        msg = f"{name} must implement RateLimiter (async hit() and reset())."
        raise ConfigurationError(msg)
    return limiter


def _optional_rate_limiter(limiter: RateLimiter | None, name: str) -> RateLimiter | None:
    """Validate an opt-in limiter like `rate_limiter`; None keeps the limit off (ADR-0031 §3)."""
    return None if limiter is None else _validate_rate_limiter(limiter, name)


def _validate_field_adapters(adapters: Sequence[FieldAdapter]) -> tuple[FieldAdapter, ...]:
    value: object = adapters  # untyped callers
    if isinstance(value, str) or not isinstance(value, list | tuple):
        msg = "field_adapters must be a list or tuple of faststudio.fields.FieldAdapter."
        raise ConfigurationError(msg)
    seen: dict[type[Any], FieldAdapter] = {}
    for adapter in value:
        if not isinstance(adapter, FieldAdapter):
            msg = f"field_adapters: {adapter!r} is not a faststudio.fields.FieldAdapter."
            raise ConfigurationError(msg)
        if adapter.match in seen:
            msg = f"field_adapters: two adapters match {adapter.match.__name__}; keep one."
            raise ConfigurationError(msg)
        seen[adapter.match] = adapter
    return tuple(value)


_STORE_METHODS = ("create", "get", "touch", "revoke", "revoke_account")


def _validate_session_store(store: SessionStore | None) -> SessionStore | None:
    if store is None:
        return None
    candidate = cast("object", store)
    if (
        isinstance(candidate, type)
        or not isinstance(candidate, SessionStore)
        or not all(inspect.iscoroutinefunction(getattr(store, m)) for m in _STORE_METHODS)
    ):
        methods = ", ".join(f"async {m}()" for m in _STORE_METHODS)
        msg = f"session_store must implement faststudio.sessions.SessionStore ({methods})."
        raise ConfigurationError(msg)
    if isinstance(store, InMemorySessionStore) and _several_workers():
        logger.warning(
            "InMemorySessionStore keeps sessions in one process, but several workers "
            "seem to run: admins will be signed out at random. Use a "
            "shared store such as faststudio.contrib.sessions.DatabaseSessionStore."
        )
    return store


def _several_workers() -> bool:
    """Best effort: a worker started by a process manager (uvicorn --workers).

    Pre-fork servers (gunicorn) are not detected; the docs say so.
    """
    return multiprocessing.parent_process() is not None


def _validate_storage(storage: Storage | None) -> Storage | None:
    if storage is None:
        return None
    candidate = cast("object", storage)
    if (
        isinstance(candidate, type)
        or not isinstance(candidate, Storage)
        or not all(
            inspect.iscoroutinefunction(getattr(storage, name))
            for name in ("save", "open", "delete")
        )
    ):
        msg = (
            "storage must implement faststudio.storage.Storage (async save(), open() and "
            "delete()), e.g. LocalStorage(root)."
        )
        raise ConfigurationError(msg)
    return storage


def _validate_theme(theme: Theme | None) -> Theme | None:
    candidate: object = theme  # untyped callers
    if candidate is not None and not isinstance(candidate, Theme):
        msg = f"theme must be a faststudio.theme.Theme, got {type(candidate).__name__}."
        raise ConfigurationError(msg)
    return theme


def _validate_audit_log(sink: AuditSink | None) -> AuditSink | None:
    if sink is None:
        return None
    candidate = cast("object", sink)
    if (
        isinstance(candidate, type)
        or not isinstance(candidate, AuditSink)
        or not inspect.iscoroutinefunction(sink.record)
    ):
        msg = "audit_log must implement faststudio.audit.AuditSink (async record())."
        raise ConfigurationError(msg)
    return sink


#: SQLModel's async session class, recognised without importing SQLModel (M61).
_SQLMODEL_ASYNC_SESSION = ("sqlmodel.ext.asyncio.session", "AsyncSession")


def _warn_sqlmodel_async_session(maker: async_sessionmaker[Any]) -> None:
    """Log once per admin when `maker` makes SQLModel's ``AsyncSession`` (or a subclass).

    SQLModel deprecates its ``execute()`` at runtime, and FastStudio's queries
    call it. The host's maker is still used as it is (ADR-0027): replacing its
    session class could drop the host's own session behaviour.
    """
    if not any(
        (getattr(cls, "__module__", None), getattr(cls, "__qualname__", None))
        == _SQLMODEL_ASYNC_SESSION
        for cls in maker.class_.__mro__
    ):
        return
    logger.warning(
        "session_maker makes SQLModel's AsyncSession (%s), which deprecates execute(): every "
        "FastStudio query calls execute() and so emits a DeprecationWarning. Pass engine= "
        "instead, or an async_sessionmaker of SQLAlchemy's AsyncSession (docs/sqlmodel.md).",
        maker.class_.__qualname__,
    )


def _dialect_name(maker: async_sessionmaker[Any], mapper: Mapper[Any]) -> str | None:
    """Return the dialect name of the engine `maker`'s sessions use for `mapper`, or None.

    Resolved as FastStudio's queries resolve it (`get_bind`: the maker's
    `binds`, then its `bind`, or the session class's own `get_bind`), on a
    session that is never used: creating one and choosing its bind open no
    connection. A maker without a bind, or a `get_bind` that fails outside a
    request, leaves the dialect unknown (#179).
    """
    try:
        session = maker()
        try:
            name: object = session.get_bind(mapper=mapper).dialect.name
        finally:
            # Never connected (`get_bind` opens nothing), so a sync close has no I/O.
            session.sync_session.close()
    except Exception as exc:  # host code (session class, get_bind): any failure means unknown
        # The type only: a message could carry a database URL.
        logger.debug(
            "no bind for %s at register() (%s)", mapper.class_.__name__, type(exc).__name__
        )
        return None
    return name if isinstance(name, str) else None


def _resolve_session_maker(
    engine: AsyncEngine | Engine | None,
    session_maker: async_sessionmaker[Any] | sessionmaker[Any] | None,
) -> async_sessionmaker[Any]:
    if (engine is None) == (session_maker is None):
        msg = "Pass exactly one of engine= or session_maker= to Admin()."
        raise ConfigurationError(msg)
    if session_maker is not None:
        if isinstance(session_maker, async_sessionmaker):
            _warn_sqlmodel_async_session(session_maker)
            return session_maker  # the host's, used as it is
        maker = _require_instance(
            session_maker,
            sessionmaker,
            "session_maker must be an sqlalchemy async_sessionmaker or a sync sessionmaker.",
        )
        from faststudio._sync_engine import coerce_sessionmaker  # noqa: PLC0415  (ADR-0027 §4)

        return coerce_sessionmaker(maker)
    if isinstance(engine, AsyncEngine):
        async_engine = engine
    elif isinstance(engine, Engine | Connection):  # a Connection gets wrap_engine's advice
        # Imported only here: async admins never load the sync-engine wrapper.
        from faststudio._sync_engine import wrap_engine  # noqa: PLC0415

        async_engine = wrap_engine(engine)
    else:
        msg = (
            "engine must be an sqlalchemy AsyncEngine or a sync Engine (create_async_engine() "
            "or create_engine())."
        )
        raise ConfigurationError(msg)
    return async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
