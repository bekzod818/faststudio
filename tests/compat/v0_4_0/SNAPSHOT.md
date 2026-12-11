# Frozen v0.4.0 snapshot (compatibility proof, v0.5 plan M42)

Copied from tag `v0.4.0` (commit `c833d0bb9788a113d03444dce29d77996d8dba9a`). Do not edit: `tests/compat/test_v0_4_0.py`
checks these hashes and runs the code against the current FastStudio.

`examples/rbac` did not change between v0.3.1 and v0.4.0 (the v0.3.1 snapshot
covers it), so this snapshot freezes `examples/basic`, which shows the v0.4
features: a composite primary key, related panels and export.

The only change from the tag: every `examples.basic.` occurrence in
`basic/*.py` (the imports, two command lines in `app.py`'s docstring and
one in a comment of `UserAdmin`) became `tests.compat.v0_4_0.basic.`, so the snapshot imports itself. Two
docstring lines that say `python -m examples.basic` (no trailing dot) are
unchanged. `__main__.py`, `create_admin.py` and the example's README were not
vendored: they are CLI entry points and their instructions; the behaviour
they start is in `app.py` and `db.py`.

The directory is excluded from ruff and from mypy's file discovery (mypy
still checks it through the test's imports), and `.gitattributes` keeps it
byte-identical on every platform (`-text`, no line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `d8d094ced67ae6d7a05d9fd7ee7d1532a5e2c368ae1ac3e43e3a09ec53eac1b0` |
| `basic/__init__.py` | `e4389ad39e03413f2e2e5ea7863546686d1a2605066609537578e8a53581afb1` |
| `basic/app.py` | `2b1474237c1647ff7355d0ba128e8a9c07343e28a2a5386ea066012cbdf6d6b6` |
| `basic/db.py` | `671de53b3e6788671fe25d563bafe7d4b1a460a46fbc20acd7f1286d693d7a41` |
| `basic/models.py` | `99d1c9d9ac3e0863bbd8e30aeaa1d801fc9d714290a8bca50803b8947d5ceeb4` |
