# FastStudio

*A modern, beautiful admin studio for FastAPI.*

> **Status: stable from 1.0.** The public API follows Semantic Versioning: a
> 1.x release never removes or breaks covered API; a deprecated name keeps
> working, with a warning, until 2.0 (security fixes aside); see
> [Stability and support](stability.md).

FastStudio adds a Django-Admin-style panel to any FastAPI application backed
by SQLAlchemy 2.0, on an async or a sync engine. You register your models with declarative `ModelAdmin`
classes and get a React UI for browsing, searching, filtering and editing
your data. The UI ships pre-built inside the Python wheel, so no Node.js is
needed.

```bash
pip install faststudio
```

![The products list in FastStudio: search, filters, sortable columns and pagination](assets/screenshot-list.png)

## Where to start

- [Getting started](getting-started.md): install, register a model, create
  the first admin account and sign in.
- [Configuration](configuration.md): every `Admin(...)` argument and
  `ModelAdmin` option.
- [Authentication](auth.md): sessions, CSRF, permissions and your own user
  model.
- [Synchronous engines](sync-engines.md): use your app's sync `Engine`.
- [SQLModel](sqlmodel.md), [internationalization](i18n.md) and
  [theming](theming.md).
- [Upgrading](upgrading.md) between releases.

## Reference

- [Architecture](architecture.md): how the pieces fit together.
- [API contract](api-contract.md): the JSON API the UI is built on.
- [Threat model](threat-model.md): what FastStudio protects against, and how.
- The architecture decision records (ADRs) and release plans, in the
  navigation.

The source, issues and the changelog are on
[GitHub](https://github.com/bekzod818/faststudio); releases are on
[PyPI](https://pypi.org/project/faststudio/).
