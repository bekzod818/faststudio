# Frozen v0.5.0 snapshot (compatibility proof, v0.6 plan M50)

Copied from tag `v0.5.0` (commit `089437f85b0e01ea186a30124192c26a3294a9d4`). Do not edit: `tests/compat/test_v0_5_0.py`
checks these hashes and runs the code against the current FastStudio.

`examples/rbac` did not change between v0.3.1 and v0.5.0 (the v0.3.1 snapshot
covers it), so this snapshot freezes `examples/basic`, which shows the v0.5
features: file and image uploads with `LocalStorage`, and dashboard widgets.

The only change from the tag: every `examples.basic.` occurrence in
`basic/*.py` (the imports, two command lines in `app.py`'s docstring and
one in a comment of `UserAdmin`) became `tests.compat.v0_5_0.basic.`, so the snapshot imports itself. Two
docstring lines that say `python -m examples.basic` (no trailing dot) are
unchanged. `__main__.py`, `create_admin.py` and the example's README were not
vendored: they are CLI entry points and their instructions; the behaviour
they start is in `app.py` and `db.py`.

The directory is excluded from ruff and from mypy's file discovery (mypy
still checks it through the test's imports), and `.gitattributes` keeps it
byte-identical on every platform (`-text`, no line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `d7cc7d15214aa9030d6269fec14269901696fee03c4ad66e439898c3de221aec` |
| `basic/__init__.py` | `e4389ad39e03413f2e2e5ea7863546686d1a2605066609537578e8a53581afb1` |
| `basic/app.py` | `b0112c8d84857979d807710d6ad3ad0968a243b523d30badf0a515512c0bfd89` |
| `basic/db.py` | `37385ef0ff916c03b26173e5f213ad25a4426734f37f46c7d1cec78c58cc0a21` |
| `basic/models.py` | `05dbeab38ff2410dec281c3c5d74ac788105c7552e1128486a24bb199160da86` |
