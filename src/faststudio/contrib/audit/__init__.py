"""The audit log stored in your database (ADR-0016).

`AuditModels(Base)` declares the events table on your declarative base,
`DatabaseAuditSink(models)` writes events to it, and `audit_admin(models)`
is a read-only "Audit log" admin::

    audit = AuditModels(Base)
    admin = Admin(app, engine=engine, auth_backend=backend,
                  audit_log=DatabaseAuditSink(audit))
    admin.register(audit_admin(audit))

FastStudio never creates the table: add it with your migrations (Alembic
autogenerate sees it) or ``Base.metadata.create_all``. Remove old events
with ``faststudio pruneaudit --older-than DAYS``.
"""

from faststudio.contrib.audit.admins import audit_admin
from faststudio.contrib.audit.models import AuditModels
from faststudio.contrib.audit.sink import DatabaseAuditSink

__all__ = ["AuditModels", "DatabaseAuditSink", "audit_admin"]
