# Releasing DevDoctor

This is the repeatable process for cutting a DevDoctor release. It is
deliberately lightweight and pre-1.0: DevDoctor follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html), and while the
major version is `0`, breaking changes are allowed in minor bumps.

> **Note on names:** the product is **DevDoctor**; the installable Python
> package and CLI are still named `devdoctor`. Keep the package and app version strings in sync.

## What is and isn't automated

- **Python packages are published on GitHub Releases.** The PyPI name
  `devdoctor` belongs to a different project. The choice of a PyPI distribution
  name is tracked in [#7](https://github.com/katagun/devdoctor/issues/7).
- **No signed desktop distributable yet.** `bun run electron:pack` produces an
  **unsigned** `.app`. A signed and notarized `.dmg`/`.zip` is deferred to
  [#6](https://github.com/katagun/devdoctor/issues/6), which is blocked on an
  Apple Developer certificate.
- **Optional release workflow.** `.github/workflows/release.yml` builds the
  Python sdist/wheel and creates the GitHub Release automatically when you push
  a `v*` tag (see [step 6](#6-tag-and-push)). You can also do every step by hand
  with the commands below.

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/) for the Python build.
- Bun and Node 24 to build the bundled web UI.
- Push access to `main` and permission to create tags and releases.
- A clean working tree on an up-to-date `main`.

## Steps

### 1. Pick the version

Decide the new `x.y.z` per SemVer based on what's in the `[Unreleased]` section
of [CHANGELOG.md](CHANGELOG.md).

### 2. Bump the package and app versions

The two must stay in sync:

- `pyproject.toml` → `[project]` `version`
- `web/package.json` → `version`
- `src/devdoctor/__init__.py` → `__version__` (used by the health endpoint)

Run `uv lock` to refresh the editable package entry. Update the GitHub wheel
URLs in the README, web guide, and rendered HTML, then regenerate the docs
bundle with `uv run --no-sync python scripts/build_llms_full.py`.

### 3. Update the changelog

In [CHANGELOG.md](CHANGELOG.md):

- Rename the `## [Unreleased]` heading to `## [x.y.z] - YYYY-MM-DD` (today's
  date), and add a fresh, empty `## [Unreleased]` section above it.
- Update the link references at the bottom of the file:

  ```markdown
  [Unreleased]: https://github.com/katagun/devdoctor/compare/vX.Y.Z...HEAD
  [x.y.z]: https://github.com/katagun/devdoctor/releases/tag/vX.Y.Z
  ```

  (The very first release replaces the `commits/main` link with these two.)

### 4. Open a release PR

Commit the version bumps and changelog on a branch, open a PR against `main`,
and let CI (Python + web) go green. Merge it.

### 5. Build the artifacts

From an up-to-date checkout of the merged commit:

```bash
# Build the web bundle before building the sdist and wheel in dist/.
(cd web && bun ci && bun run build)
uv build
```

The sdist and wheel include the bundle from
`src/devdoctor/web/_static/dist`.

Smoke-test the wheel in a fresh Python environment before pushing the tag.
Install the wheel with the `web` extra, run `devdoctor providers`, and launch
`devdoctor serve --no-browser`. Check `/api/health` and open the Providers and
Dashboard pages to verify the bundled assets load. Repeat the install from the
published GitHub asset to verify what users receive.

For the desktop app (macOS only, unsigned):

```bash
cd web
bun ci
bun run electron:pack   # → web/release/…/DevDoctor.app (unsigned)
```

### 6. Tag and push

```bash
git checkout main
git pull
git tag vX.Y.Z
git push origin vX.Y.Z
```

### 7. Create the GitHub Release

If `.github/workflows/release.yml` is present, pushing the `vX.Y.Z` tag builds
the sdist/wheel and creates the GitHub Release with those artifacts attached
automatically. Then edit the release notes to paste in the changelog section for
this version.

To do it manually instead:

```bash
gh release create vX.Y.Z \
  --title "vX.Y.Z" \
  --notes "<paste the CHANGELOG section for x.y.z>" \
  dist/*
```

Attach the unsigned `DevDoctor.app` (zipped) if you want to share the desktop
build, noting that it is unsigned until [#6](https://github.com/katagun/devdoctor/issues/6).

### 8. PyPI (deferred)

Use GitHub release assets until a PyPI distribution name is selected and
publishing access is configured. Track that decision in
[#7](https://github.com/katagun/devdoctor/issues/7).
