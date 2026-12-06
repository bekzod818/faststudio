# Frozen v0.3.1 snapshot (compatibility proof, v0.4 plan M33)

Copied from tag `v0.3.1` (commit `29b9b9d362f179d65140789b9901a15747c0f63a`). Do not edit: `tests/compat/test_v0_3_1.py`
checks these hashes and runs the code against the current FastStudio.

The only change from the tag: every `examples.rbac.` occurrence in `rbac/*.py`
(the import and two command lines in `app.py`'s docstring) became
`tests.compat.v0_3_1.rbac.`, so the snapshot imports itself. Two docstring
lines that say `python -m examples.rbac` (no trailing dot) are unchanged.
`__main__.py` and the example's README were not vendored: they are a CLI
entry point and its instructions; the behaviour they start is in `app.py`.

The directory is excluded from ruff and from mypy's file discovery (mypy
still checks it through the test's imports), and `.gitattributes` keeps it
byte-identical on every platform (`-text`, no line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `75f51f3471f9e1d4facd8356d89f1fe6c929cd5c456b06b6fd1a53b14227faf1` |
| `rbac/__init__.py` | `4b16a5735f0bdfd3e44cad983589dd0b85afaa4ba402bbc660d0b6d937cbcd7a` |
| `rbac/app.py` | `f35d3d4b0ea367a0c38f9c16ee2f8d8b5d5d7f02d2bfad5cf359e00bac615d43` |
| `rbac/models.py` | `227c3ef1954dcb27640568174aa69e8e82c77ca5693b79dd3367e697fa74387a` |
