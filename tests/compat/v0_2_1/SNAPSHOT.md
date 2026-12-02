# Frozen v0.2.1 snapshot (compatibility proof, v0.3 plan M23)

Copied from tag `v0.2.1` (commit `52ad4091b0618946533418c07fda356983d9ee09`). Do not edit: `tests/compat/test_v0_2_1.py`
checks these hashes and runs the code against the current FastStudio.

The only change from the tag: every `examples.rbac.` occurrence in `rbac/*.py`
(the imports and two command lines in `app.py`'s docstring) became
`tests.compat.v0_2_1.rbac.`, so the snapshot imports itself. Two docstring
lines that say `python -m examples.rbac` (no trailing dot) are unchanged.
`__main__.py` and the example's README were not vendored: they are a CLI
entry point and its instructions; the behaviour they start is in `app.py`.

The directory is excluded from ruff and from mypy's file discovery (mypy
still checks it through the test's imports), and `.gitattributes` keeps it
byte-identical on every platform (`-text`, no line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `1c063055af493aa9780ea00894aee7e69c80ac7d41ca294764c884703df0bbca` |
| `rbac/__init__.py` | `4b16a5735f0bdfd3e44cad983589dd0b85afaa4ba402bbc660d0b6d937cbcd7a` |
| `rbac/app.py` | `ebfad10b16592ba3714b783ea37584f8e3cb01b8ada0c1241233d0c962667293` |
| `rbac/models.py` | `e3f7328862a9a4eae9210f9b541d11b2a5ca7be52c0bb1ef6f6d570bc40ae7bf` |
