# Deprecations

Everything that is deprecated and still works, with what to use instead.
Each deprecated thing emits `faststudio.FastStudioDeprecationWarning`,
which names the replacement and the release that removes it.
[Stability and support](stability.md) explains the rules: deprecations land
only in minor releases, and from 1.0 a deprecated thing is removed only in
the next major release.

Nothing is deprecated at the moment. The 1.0 API audit
([ADR-0030](adr/0030-public-api-at-1-0.md)) renamed nothing and made
nothing private, so 0.8 deprecates nothing.

| What | Deprecated in | Removed in | Use instead |
|---|---|---|---|

To fail your tests on every deprecation warning your app triggers, use
pytest's `-W` option (Python's own `python -W` cannot name a class from a
package that is not imported yet):

```bash
pytest -W error::faststudio.FastStudioDeprecationWarning
```
