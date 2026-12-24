# Frozen v0.7.1 snapshot (compatibility proof, v1.0 plan)

Copied from tag `v0.7.1` (commit `430e1497dd9d4f32cb2fd89da94b520d7d7a71ac`) with
`git show v0.7.1:<path>`. Do not edit: `tests/compat/test_v0_7_1.py` checks these
hashes and runs the code against the current FastStudio.

This snapshot freezes the README and the two examples v0.7 added:
`examples/sync`, an existing sync SQLAlchemy app (`create_engine`, its own
`def` route and a `run_sync` action) adopting FastStudio, and
`examples/sqlmodel`, SQLModel table models on an async engine with a
`FieldAdapter`. `examples/basic` is not vendored: `git diff v0.6.0 v0.7.1 --
examples/basic` is empty, so the v0.6.0 snapshot already covers it, and
`examples/rbac` is covered by the v0.3.1 snapshot. `README.md`, the
`__init__.py` files and both `models.py` are byte-identical to the tag.

The only change from the tag: every `examples.sync.` occurrence in
`sync/app.py` (the import of `models` and the `createadmin` command line in
the docstring) became `tests.compat.v0_7_1.sync.`, and every
`examples.sqlmodel.` occurrence in `sqlmodel/app.py` (the same two places)
became `tests.compat.v0_7_1.sqlmodel.`, so the snapshot imports itself. The
docstring lines that say `python -m examples.sync` or `python -m
examples.sqlmodel` (no trailing dot) are unchanged. `__main__.py` and the
examples' READMEs were not vendored: they are CLI entry points and their
instructions; the behaviour they start is in `app.py`.

The v0.7.1 README's quickstart shows an async engine only; the test runs it
unchanged, and runs the sync example's own steps (first start, then
`faststudio createadmin --app ...sync.app:create_app`) for the sync engine.

SQLModel keeps every table model of a process in one registry and
`SQLModel.metadata`, and `examples/sqlmodel` defines the same tables and class
names, so the test imports `sqlmodel/models.py` with a registry of its own
(as a v0.7.1 app, alone in its process, has). The tests that need SQLModel
skip when it is not installed.

The directory is excluded from ruff and from mypy's file discovery (mypy
still checks it through the test's imports), and `.gitattributes` keeps it
byte-identical on every platform (`-text`, no line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `cc2dfb7b2ad8caaec7bd604d7aab3abc19aa03911f376001701a735e07015427` |
| `sync/__init__.py` | `1929c2c751805a13da2125a7b5712fce2b4f8bff911206dc3903a0b7f54e7337` |
| `sync/app.py` | `d0c13ba5ba71f0aaa3f05a6de4824e3ff53048dcb8cae7353b582e39118ccad7` |
| `sync/models.py` | `083218551289fd2491be3bf86279f56c3bfd4f8e74d6c7daf3de9dd8d1600a4f` |
| `sqlmodel/__init__.py` | `faa310c52ee1ce4526be77645cdf8b08851d2e3cbb17594656d24940b80484ac` |
| `sqlmodel/app.py` | `0a5f27f53d9a7e76083c0461746200a07e88d0272c66c97c49bd9134ba858618` |
| `sqlmodel/models.py` | `ca214f2bd56cdbec047ea2f62ca56d6a9616dcd3b367629b544963aed9bdb12b` |
