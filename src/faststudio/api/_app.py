"""Build the isolated admin FastAPI application (ADR-0006)."""

from __future__ import annotations

from fastapi import FastAPI
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp

from faststudio._spa import AdminRootRecorder, SpaSite
from faststudio.api._branding import add_branding_route
from faststudio.api._context import AdminContext
from faststudio.api._session_refresh import SessionRefreshMiddleware
from faststudio.api.actions import router as actions_router
from faststudio.api.auth import protected_router, public_router
from faststudio.api.dashboard import router as dashboard_router
from faststudio.api.errors import install_error_handlers
from faststudio.api.export import router as export_router
from faststudio.api.models import router as models_router
from faststudio.api.passwords import own_router as own_password_router
from faststudio.api.passwords import router as password_router
from faststudio.api.sessions import router as sessions_router
from faststudio.api.uploads import router as uploads_router
from faststudio.api.uploads import upload_router
from faststudio.api.write import router as write_router
from faststudio.security.csrf import CsrfMiddleware
from faststudio.security.headers import SecurityHeadersMiddleware
from faststudio.security.origin import SameOriginGuard


def create_admin_app(context: AdminContext) -> FastAPI:
    """Create the admin sub-application with its API routers.

    New data routes go on `protected_router` (session required); only login
    and, with a theme, the branding files are public. A test enumerates every
    route to enforce this.
    """
    site = SpaSite(context.static_dir, context.settings, branding=context.branding)
    app = FastAPI(
        title=context.settings.title,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
    )
    app.state.faststudio = context
    app.include_router(public_router)
    app.include_router(protected_router)
    app.include_router(models_router)
    app.include_router(dashboard_router)
    app.include_router(export_router)
    app.include_router(uploads_router)
    app.include_router(upload_router)
    app.include_router(write_router)
    app.include_router(actions_router)
    app.include_router(own_password_router)
    app.include_router(password_router)
    app.include_router(sessions_router)
    if context.branding is not None:
        add_branding_route(app, context.branding)
    app.mount(
        "/assets",
        StaticFiles(directory=context.static_dir / "assets", check_dir=False),
        name="assets",
    )
    install_error_handlers(app, site)
    return app


def wrap_admin_app(app: ASGIApp, context: AdminContext) -> ASGIApp:
    """Outer layers, outermost first: headers, admin root, session refresh, origin, CSRF.

    The headers layer also negotiates the request locale (ADR-0025 §2), so
    every inner layer, including CSRF and origin refusals, can read it.

    The headers layer stays outermost so a response carrying a refreshed
    session cookie is `Cache-Control: no-store` like every other one.
    `current_user` relies on the refresh layer for the sliding idle timeout:
    without it, `offer_refresh` does nothing and idle sessions simply expire.
    """
    settings = context.settings
    return SecurityHeadersMiddleware(
        AdminRootRecorder(SessionRefreshMiddleware(SameOriginGuard(CsrfMiddleware(app, context)))),
        locales=settings.locales,
        default_locale=settings.default_locale,
    )
