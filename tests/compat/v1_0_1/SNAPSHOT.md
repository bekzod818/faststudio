# Frozen v1.0.1 snapshot (compatibility proof, ADR-0029 §5)

Copied from tag `v1.0.1` (commit `e33142a0b89e67eef18981f20e7ab75f6df50570`) with
`git show v1.0.1:<path>`. Do not edit: `tests/compat/test_v1_0_1.py` checks these
hashes and runs the code against the current FastStudio.

This is the snapshot of the 1.0 minor, taken at its latest patch release.
It freezes the README only; `README.md` is byte-identical to the tag. No
example is vendored: `git diff v0.8.0 v1.0.1 -- examples` is empty, so the
earlier snapshots already cover every example as v1.0.1 shipped it
(`examples/basic` in v0.6.0, `examples/rbac` in v0.3.1, `examples/sync` and
`examples/sqlmodel` in v0.7.1).

From v0.8.0 the README changed only in its status note (stable from 1.0,
SemVer) and in the tag in the screenshot URLs; its quickstart is the same.
The test runs that quickstart unchanged, checks that it emits no warning
at all on the current FastStudio (a warning-free 1.0 app runs unchanged on
every 1.x, ADR-0029 §5), and exercises what the quickstart's `UserAdmin`
declares through the public API: `search_fields`, `list_filter`, `exclude`
and `can_create = False`.

The directory is excluded from ruff and from mypy's file discovery, and
`.gitattributes` keeps it byte-identical on every platform (`-text`, no
line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `1d4c2503ae5bfe9f19dd4bd0508d6debc060482c27d2c05e01de57f10dddc154` |
