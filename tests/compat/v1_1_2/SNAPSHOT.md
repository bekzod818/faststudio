# Frozen v1.1.2 snapshot (compatibility proof, ADR-0029 §5)

Copied from tag `v1.1.2` (commit `6169154311df05af53daab20c8f1247fbcfae2a9`) with
`git show v1.1.2:<path>`. Do not edit: `tests/compat/test_v1_1_2.py` checks these
hashes and runs the code against the current FastStudio.

This is the snapshot of the 1.1 minor, taken at its latest patch release.
It freezes the README and `examples/basic`, the one example that changed
since v1.0.1 (`git diff v1.0.1 v1.1.2 -- examples` touches only
`examples/basic`): it labels its `Status` and `Role` choices per locale
(`choice_labels`, ADR-0033) and filters products by category, created-at
and price, and tasks by due date (ADR-0032). The earlier snapshots cover
the other examples (`examples/rbac` in v0.3.1, `examples/sync` and
`examples/sqlmodel` in v0.7.1). `models.py` and the branding files are
byte-identical to the v0.6.0 snapshot's.

From v1.0.1 the README's quickstart is the same; its configuration table
gained `login_notice`, `write_rate_limiter`, `export_rate_limiter` and
`LocalStorage(quota_bytes=)` (ADR-0031). The test runs the quickstart
unchanged and checks that it emits no warning, exercises what 1.1 added to
`examples/basic`, and runs that example with those documented options,
and `ModelUserBackend(protected_usernames=)`, documented in docs/auth.md
(ADR-0031 §2), switched on: it wraps the module's `Admin`, `ModelUserBackend` and
`LocalStorage` names, and does not change its code.

The only change from the tag: every `examples.basic.` occurrence in
`basic/*.py` (the imports, two command lines in `app.py`'s docstring and
one in a comment of `UserAdmin`) became `tests.compat.v1_1_2.basic.`, so
the snapshot imports itself. Two docstring lines that say
`python -m examples.basic` (no trailing dot) are unchanged. The branding
files are copied byte for byte. `__main__.py`, `create_admin.py` and the
example's README were not vendored: they are CLI entry points and their
instructions; the behaviour they start is in `app.py` and `db.py`.

The directory is excluded from ruff and from mypy's file discovery (mypy
still checks it through the test's imports), and `.gitattributes` keeps it
byte-identical on every platform (`-text`, no line-ending conversion).

| File | SHA-256 |
|---|---|
| `README.md` | `6a7472b12ceaf62f53866931abc9fdaabe0759956a29ba9302a49a22ddd0c849` |
| `basic/__init__.py` | `e4389ad39e03413f2e2e5ea7863546686d1a2605066609537578e8a53581afb1` |
| `basic/app.py` | `923d5f76d134d8620bfd06b962021577aac166538f461525e62e45438db6e2c0` |
| `basic/db.py` | `010b7f1a61ecd23d4a767a2efc2303ec6b9fa5c215a5aa65c568b5a713bed6c0` |
| `basic/models.py` | `05dbeab38ff2410dec281c3c5d74ac788105c7552e1128486a24bb199160da86` |
| `basic/branding/favicon.png` | `5634b5efff35e05bb576eea477aff873ba86f41f5e01024977b738ff9bfbf91f` |
| `basic/branding/logo-dark.svg` | `1da9ed71e9b0478a9e04ca7abdae9709f713b2092ad5360114aad70a43ffa93a` |
| `basic/branding/logo.svg` | `6c7c89671ece0f5ecc6de7008f26108e686652f1114745aea963f769636fcc02` |
