# Frozen v0.6.0 snapshot (compatibility proof, v0.7 plan)

Copied from tag `v0.6.0` (commit `7ffba9674d5cfeb3d1fbea2b7f9b1cdc20e84313`). Do not edit: `tests/compat/test_v0_6_0.py`
checks these hashes and runs the code against the current FastStudio.

`examples/rbac` did not change between v0.3.1 and v0.6.0 (the v0.3.1 snapshot
covers it), so this snapshot freezes `examples/basic`, which shows the v0.6
features: three locales (English, Uzbek and Russian) with labels and
dashboard titles per locale (`LocalizedText`), and a `Theme` with a primary
color per mode, a logo, a dark-mode logo and a favicon (`basic/branding/`).
`db.py` and `models.py` are the same as in v0.5.0.

The only change from the tag: every `examples.basic.` occurrence in
`basic/*.py` (the imports, two command lines in `app.py`'s docstring and
one in a comment of `UserAdmin`) became `tests.compat.v0_6_0.basic.`, so the snapshot imports itself. Two
docstring lines that say `python -m examples.basic` (no trailing dot) are
unchanged. The branding files are copied byte for byte. `__main__.py`,
`create_admin.py` and the example's README were not vendored: they are CLI
entry points and their instructions; the behaviour they start is in
`app.py` and `db.py`.

The directory is excluded from ruff and from mypy's file discovery (mypy
still checks it through the test's imports), and `.gitattributes` keeps it
byte-identical on every platform (`-text`, no line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `ec3e145331f6f854a21fc3bc4990b0de63f7f09c1c9553dc8520bc346b2d360d` |
| `basic/__init__.py` | `e4389ad39e03413f2e2e5ea7863546686d1a2605066609537578e8a53581afb1` |
| `basic/app.py` | `2bed78ddeb2cf2699effefc4321dbc386934f7ed6db22ad3d1a2632b45db1464` |
| `basic/db.py` | `510df518052d1fef6cb1003740e89b494dd9aea2234324a0dc8590a1b69faeb4` |
| `basic/models.py` | `05dbeab38ff2410dec281c3c5d74ac788105c7552e1128486a24bb199160da86` |
| `basic/branding/favicon.png` | `5634b5efff35e05bb576eea477aff873ba86f41f5e01024977b738ff9bfbf91f` |
| `basic/branding/logo-dark.svg` | `1da9ed71e9b0478a9e04ca7abdae9709f713b2092ad5360114aad70a43ffa93a` |
| `basic/branding/logo.svg` | `6c7c89671ece0f5ecc6de7008f26108e686652f1114745aea963f769636fcc02` |
