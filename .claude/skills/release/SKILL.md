---
name: release
description: The full FastStudio release procedure - version bump, changelog, local verification, TestPyPI dry run, then PyPI via tag with Trusted Publishing. Use when preparing any release. Publishing, tagging and pushing always need the maintainer's explicit confirmation.
---

# Release procedure

**Rule: never run `git push`, `git tag`, `gh release` or any publish command
without the maintainer explicitly confirming that exact step.**

## 0. Choose the ref (ADR-0029 §3)
`REF` is the branch the release is built from; every step below takes it.
- **`main`**: a minor or major release, and a patch while `main` has
  nothing unreleased beyond the patch.
- **`release/1.N`**: a patch of an earlier 1.x minor, or of the current one
  when `main` already holds unreleased work. See §6 and §7. Only after the
  maintainer has protected `release/*` branches (a settings change only they
  make); until then, no release is made from such a branch.

`release.yml` refuses to build any other ref (`check_release_tag.py --ref`).
The preparation branch itself is **never** named `release/*`: use
`chore/release-X.Y.Z`, so it cannot be mistaken for a maintenance branch.

## 1. Prepare (on a `chore/release-X.Y.Z` branch off `REF`)
1. Choose version (SemVer; from 1.0 a breaking change needs a major).
   Pre-releases: `X.Y.ZrcN`.
2. Set `__version__` in `src/faststudio/__init__.py`.
3. CHANGELOG: move "Unreleased" to `## [X.Y.Z] - YYYY-MM-DD`, update links.
   Pin README image URLs (`raw.githubusercontent.com/.../main/...`) to the
   tag `vX.Y.Z` so the PyPI page never changes with `main`.
4. Check the section against the stability rules (ADR-0029 §2, §5):
   `uv run python scripts/check_changelog_policy.py X.Y.Z`. From 1.0, a 1.x
   minor or patch has no **Removed** entry and no **Changed** entry marked
   **Breaking**, and a patch has no **Deprecated** entry. Entries marked
   **Security** pass:
   - **§1.7 (vulnerability fix):** only for a GitHub security advisory or a
     CVE that the maintainer confirms. May ship in a patch. Prefers a
     startup `ConfigurationError` to a silent change. A warning it adds is a
     `faststudio` log record, never `warnings.warn`.
   - **§1.8 (tighter security default):** headers, CSP, cookie attributes,
     session lifetimes, hash cost, the secret-strength rule, rate and size
     limits. Minor releases only. The entry names the old and the new value
     and how to restore the old one where that is safe. If the new value
     would stop an app that starts today, the previous minor must already
     have logged a startup warning.
   Confirm each **Security** entry with the maintainer before tagging.
5. Every **Deprecated** entry has a row in `docs/deprecations.md`, a test
   asserting the exact `FastStudioDeprecationWarning`, and a test that the
   old path still works (ADR-0029 §2).
6. Commit: `chore(release): prepare vX.Y.Z`. Open a PR against `REF`, wait
   for green CI, merge.

## 2. Verify locally (show all output)
Check the `Test (SQLAlchemy main, allowed to fail)` job of the last finished CI
run on `$REF` first. It cannot fail CI (the run stays green), so look at the job
itself:
```bash
# Push or manual runs only: a fork's pull request from its own branch of that name also matches.
run=$(gh run list --workflow ci.yml --branch "$REF" --status completed --limit 20 --json databaseId,event --jq '[.[] | select(.event != "pull_request")][0].databaseId')
gh run view "$run" --json jobs --jq '.jobs[] | select(.name | startswith("Test (SQLAlchemy main")) | .conclusion'
```
Only `success` passes. Anything else (`failure`, `cancelled`, `skipped` or no
output) means: read the job log, or rerun it with
`gh workflow run ci.yml --ref "$REF"`, before releasing. CI does not run on
pushes to `release/*`: after merging into one, start it with that command.
```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest --cov
pnpm -C frontend install --frozen-lockfile
pnpm -C frontend lint && pnpm -C frontend test && pnpm -C frontend build
rm -rf dist && uv build && uv run python scripts/verify_wheel.py dist/*.whl
uvx --from twine==7.0.0 twine check --strict dist/*          # PyPI metadata + README rendering
uv venv /tmp/fs-rel && uv pip install --python /tmp/fs-rel/bin/python dist/*.whl pytest pytest-asyncio httpx aiosqlite
FASTSTUDIO_WHEEL_SMOKE=1 /tmp/fs-rel/bin/python -m pytest tests/e2e -m e2e -p no:cacheprovider
uv run python scripts/changelog_notes.py X.Y.Z
```

## 3. TestPyPI (after confirmation)
```bash
gh workflow run release.yml -f target=testpypi --ref "$REF"
gh run watch
```
Then install in a clean venv. Take **only** the FastStudio wheel from
TestPyPI and every dependency from PyPI: never `--extra-index-url`, which
lets anything uploaded to TestPyPI under a dependency's name win the
resolution (dependency confusion). `--isolated` ignores any pip.conf or
`PIP_*` variable that would add an extra index; `--only-binary :all:` never
builds (runs) a TestPyPI sdist.
```bash
cd "$(mktemp -d)" && python3 -m venv --clear venv
venv/bin/pip download --isolated --no-deps --only-binary :all: -d wheel \
  -i https://test.pypi.org/simple/ faststudio==X.Y.Z
gh run download <run-id> -n dist -D dist          # the wheel the workflow built
shasum -a 256 wheel/*.whl dist/*.whl              # equal hashes (Linux: sha256sum)
venv/bin/pip install --isolated -i https://pypi.org/simple/ wheel/*.whl aiosqlite uvicorn
```
Then run the README quickstart (`createadmin` needs a terminal).

## 4. PyPI (after confirmation)
```bash
git switch "$REF" && git pull --ff-only
git tag -a vX.Y.Z <merge-sha> -m "FastStudio vX.Y.Z"   # annotated, on the release PR's merge commit
git push origin vX.Y.Z
```
The tag triggers `release.yml`: build → publish to PyPI (environment `pypi`,
needs reviewer approval) → GitHub release with changelog notes.

## 5. After
- Point README image URLs back to `main`.
- Verify https://pypi.org/project/faststudio/ and the GitHub release.
- Add a fresh `## [Unreleased]` section; bump `__version__` to the next
  `.dev0`.
- On a `release/1.N` branch, forward-port any fix that `main` lacks in a
  normal PR to `main`.

## 6. Patch from `release/1.N`
For a fix to an earlier 1.x minor, or to the current one when `main`
already holds unreleased work:
1. If `release/1.N` does not exist, the maintainer creates it at the latest
   `v1.N.x` tag, so patches already released from `main` are kept
   (`git switch -c release/1.N v1.N.x`, push needs their OK).
2. Cherry-pick the fix (`git cherry-pick -x <sha>`) onto a branch off
   `release/1.N`, open the PR against `release/1.N`, full gate and reviews.
3. Then §1 to §5 with `REF=release/1.N`: CHANGELOG entry under the patch
   version, `check_changelog_policy.py` (a patch has no **Deprecated** and
   no **Removed**/**Breaking** unless **Security** with its GHSA or CVE id).

## 7. Security backport (embargoed)
1. Prepare the fix in the GitHub security advisory's private fork, not in a
   public PR (ADR-0029 §3).
2. Make one fix per supported line: `main` and each `release/1.N` still
   inside its window (docs/stability.md, SECURITY.md table).
3. CI does not run in the private fork: run the full local gate (§2) on each
   line's fix there, and get the security review, before anything merges.
4. `release.yml` builds only refs of the public repository, so the fixes
   must be merged before any build. With the maintainer's OK, in one
   sitting: merge the advisory's fixes into each `REF`; skip TestPyPI (it
   would publish the patched wheel during the embargo); tag each line and
   publish to PyPI (§4); then publish the advisory. The fix is public from
   the merge on, so keep that window as short as possible.
