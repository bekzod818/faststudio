"""Server-side sessions stored in your database (ADR-0017 §12).

`SessionModels(Base)` declares the sessions table on your declarative base,
and `DatabaseSessionStore(models, session_maker)` keeps sessions in it::

    sessions = SessionModels(Base)
    admin = Admin(app, engine=engine, auth_backend=backend,
                  session_store=DatabaseSessionStore(sessions, session_maker))

FastStudio never creates the table: add it with your migrations (Alembic
autogenerate sees it) or ``Base.metadata.create_all``. Remove expired
sessions with ``faststudio clearsessions``.
"""

from faststudio.contrib.sessions.models import SessionModels
from faststudio.contrib.sessions.store import DatabaseSessionStore

__all__ = ["DatabaseSessionStore", "SessionModels"]
