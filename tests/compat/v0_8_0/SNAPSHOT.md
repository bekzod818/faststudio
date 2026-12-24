# Frozen v0.8.0 snapshot (compatibility proof, v1.0 plan)

Copied from tag `v0.8.0` (commit `c78affe9bebc380e4082af20547bf8f544232756`) with
`git show v0.8.0:<path>`. Do not edit: `tests/compat/test_v0_8_0.py` checks these
hashes and runs the code against the current FastStudio.

This snapshot freezes the README only; `README.md` is byte-identical to the
tag. No example is vendored: `git diff v0.7.1 v0.8.0 -- examples` is empty,
so the earlier snapshots already cover every example as v0.8.0 shipped it
(`examples/basic` in v0.6.0, `examples/rbac` in v0.3.1, `examples/sync` and
`examples/sqlmodel` in v0.7.1).

The v0.8.0 README's quickstart shows an async engine only; the test runs it
unchanged, and checks that it emits no warning at all on the current
FastStudio (a warning-free 0.8 app runs unchanged, ADR-0029 §5). The public
additions of 0.8 (`ModelAdmin.help_texts`, the public `faststudio.exceptions`
module and `FastStudioDeprecationWarning`, `except FastStudioError` catching
`ActionRefused`, `WriteRefused`, `RateLimiterUnavailable` and
`StoreUnavailable`, the `WriteRefused` codes, the keyword-only `Theme`) are not in the
README or an example: the test writes that code itself, the way the v0.8.0
docs (`configuration.md`, `upgrading.md`, `stability.md`, `theming.md`) show it.
That code is not hash-pinned, but its assertions are public assertions
(ADR-0029 §5, ADR-0030 §8) and change only through an ADR.

The directory is excluded from ruff and from mypy's file discovery, and
`.gitattributes` keeps it byte-identical on every platform (`-text`, no
line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `9088e09060a608174946b65920f6eb7b36fb737956c5deeaab9e461327e9af40` |
