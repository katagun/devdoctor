# DevDoctor

[![CI](https://github.com/katagun/devdoctor/actions/workflows/ci.yml/badge.svg)](https://github.com/katagun/devdoctor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

DevDoctor is a local developer workstation resource manager.

Today it includes the original devdoctor workflow: repeatable disk-cache
analysis and interactive cleanup for macOS and Linux. The Python distribution
and CLI are named `devdoctor`.

**[See what it does → sysaidmin.com](https://sysaidmin.com/)**

Docs: start with the [end-to-end tutorial](docs/tutorial.md) ([rendered
version](site/docs/tutorial.html)), then dip into the [CLI
reference](docs/cli-reference.md), [provider catalogue](docs/providers.md),
and [FAQ](docs/faq.md). Agents and LLMs: read [docs/agents.md](docs/agents.md)
(`llms.txt` / `llms-full.txt` ship at the site root).

## Install

Install this project from [GitHub Releases](https://github.com/katagun/devdoctor/releases/latest)
or the repository. The PyPI name `devdoctor` belongs to a different project.

```bash
uv tool install --from git+https://github.com/katagun/devdoctor devdoctor
# or from a local clone:
uv tool install .
```

## Commands

```bash
devdoctor diagnose --json            # compact disk summary for an agent, without local paths
devdoctor scan                       # Rich table of all known caches, sorted by size
devdoctor scan --json                # same, as JSON to stdout
devdoctor scan --min-size 100M --risk safe,reclaimable
devdoctor scan --older-than 6mo --sort age   # untouched for six months, oldest first
devdoctor scan --coverage            # + the largest directories no provider accounts for

devdoctor duplicates                 # review exact copies of files 50 MB and larger
devdoctor duplicates --min-size 100M --json

devdoctor recipe                     # emit a commented-out cleanup shell script
devdoctor recipe --provider ollama   # only one section
devdoctor recipe -o /tmp/cleanup.sh  # write to file

devdoctor clean                      # preview: the report table, no prompts, no shell calls
devdoctor clean --execute            # shows the plan, prompts per entry, confirms once, then runs
devdoctor clean --execute --yes-safe # safe entries need no per-entry prompt
devdoctor clean --execute --yes-safe --yes   # unattended: plan still prints, no confirmation
devdoctor clean --execute --risk safe --provider uv-cache   # scope a run
devdoctor history                    # past cleanup runs (CLI and web UI share one log)
devdoctor history 1                  # the newest run, entry by entry

devdoctor snapshot --note "before cleanup"
devdoctor diff                       # latest two snapshots
devdoctor diff --to live             # last snapshot vs current

devdoctor providers                  # show registered providers and their availability
```

From a repository checkout, run `uv run devdoctor scan --provider codex-cli-storage`
to inspect Codex CLI storage. On macOS, `codex-desktop-cache` offers cleanup
for verified caches. Artifact sessions, component and certificate revocation
data, and staged updates are advice only. See the
[provider catalogue](docs/providers.md) for the paths and scan commands.

### What a cleanup run shows

Before anything runs, `clean --execute` prints the plan — every entry with its
path, risk, estimated reclaim and the exact command — and asks once. While it
runs, each entry prints a line as it finishes (`✓` done, `✗` failed with the
command's error, `-` skipped with the reason, `·` advice-only — no command was
run). The summary states estimated
reclaimed versus planned and the measured free-space change; sizes are
estimates, DevDoctor does not measure freed bytes. Every run is recorded;
`devdoctor history` reads it back. On macOS, freed blocks can stay held by
APFS local snapshots for a while — the summary says so when the measured
change is far below the estimate. The `time-machine-local-snapshots` provider
(macOS only) lists those snapshots and offers to delete all but the newest.

## Safety model

- `clean` defaults to **preview only** — zero prompts, zero shell commands.
- `recipe` always emits a **commented-out** script. You review and uncomment what you want.
- Entries are labelled **safe / reclaimable / dangerous**. DANGEROUS entries are *skipped* unless you pass `--allow-dangerous`.
- Disk figures distinguish **footprint** (allocated storage), **estimated
  reclaimable** space, and **shared** hard-linked allocations. Cleanup results
  remain estimates unless a future provider explicitly verifies the post-clean size.
- Cleanup is modeled as typed path deletion, argv command, or non-executable
  advice actions; commands never pass through a shell.
- Unused Docker volumes are reviewed and removed individually. Anonymous volumes
  are reclaimable; named volumes are dangerous and stay off by default because
  they may contain durable application data.

Provider families now cover JavaScript (npm, pnpm, Yarn, Bun, and bounded
`node_modules` discovery), Python/Conda, Go, Rust/Cargo, .NET/NuGet, Android,
Xcode/iOS, containers, browsers, desktop applications, local AI tooling, git
worktrees, and Time Machine local snapshots (macOS only). Project discovery
is bounded to common code roots or the
colon-separated paths in `DEVDOCTOR_PROJECT_ROOTS`.

### Git worktrees

Coding agents and `git worktree add` leave full checkouts behind, each with its
own `node_modules`, virtualenvs and build output. The `git-worktrees` provider
lists every linked worktree that the repositories under your project roots
register, wherever it lives on disk, and classifies each one without writing to
the repository or using the network (on git before 2.44, a partial clone may
still fetch missing objects). It needs git 2.36 or later.

| State | Offered as |
|---|---|
| integrated, clean, no nested repositories or protected ignored data | **reclaimable**: `git worktree remove <path>`, never `--force` |
| integrated, uncommitted changes | advice |
| contains nested repository | advice |
| contains ignored files outside recognized dependency and cache directories | advice |
| not integrated | advice |
| locked, broken pointer, no default branch, git error, unverifiable | advice |

*Integrated* means merging the worktree's HEAD into the default branch
(`origin/HEAD`, then `origin/main`, then `origin/master`) would change nothing.
`git merge-tree` detects this for squash and rebase merges too on git 2.38 or
later; older git and partial clones detect only true merges and fast-forwards.
A worktree holding another repository or worktree, even under an ignored path,
is never offered, because `git worktree remove` would delete it.
Ignored files such as `.env` and local databases also block removal. The only
exceptions are whole ignored directories named `node_modules`, `__pycache__`,
`.pytest_cache`, `.mypy_cache` or `.ruff_cache`. The contents of
a removable worktree are counted once, under the worktree, instead of again by
their own providers. Cleanup re-checks each worktree immediately before removing
it, so one that changed after the scan is skipped.

```bash
devdoctor scan --provider git-worktrees
devdoctor clean --execute --provider git-worktrees
```

### Time Machine local snapshots

On macOS, hourly Time Machine local snapshots hold blocks other cleanups
cannot free. The `time-machine-local-snapshots` provider lists them via
`tmutil listlocalsnapshots /` and offers one bundle — deleting all but the
newest restore point, newest first — plus one entry per snapshot. macOS
system-update snapshots (`com.apple.os.update-*`) are never touched, and
deleting local snapshots never touches the external backup.

```bash
devdoctor scan --provider time-machine-local-snapshots
devdoctor clean --execute --provider time-machine-local-snapshots
```

## Web UI

```bash
# Install the GitHub release wheel with the web extra
uv tool install 'devdoctor[web] @ https://github.com/katagun/devdoctor/releases/download/v0.11.0/devdoctor-0.11.0-py3-none-any.whl'

# Launch
devdoctor serve
# → opens http://127.0.0.1:<random-port> in your browser
```

Flags:

- `--port N` — bind a specific port (0 = random free port, default).
- `--no-browser` — do not auto-open the default browser.

While a scan runs, the Disk page shows live progress — providers finished,
bytes found so far and which providers are running — over
`GET /api/scan/progress` (server-sent events).

Dev loop:

```bash
# One-time: install the SPA dependencies
cd web && bun install --frozen-lockfile && cd ..

# Terminal 1: FastAPI
uv run --extra web devdoctor serve --port 8731 --no-browser

# Terminal 2: Vite with HMR (proxies /api to 8731)
cd web && bun run dev
```

Open http://localhost:5173.

For a production-style run, use the deploy helper to build the web bundle
and install it with DevDoctor.

```bash
./scripts/deploy.sh                       # install web deps + build + reinstall
./scripts/deploy.sh --skip-bun-install    # skip `bun install` when node_modules is fresh
./scripts/deploy.sh --help                # show what each step does and why
devdoctor serve
```

The script runs the three steps you otherwise have to remember in order:

```bash
cd web && bun run build && cd ..
uv cache clean devdoctor  # drop the stale wheel built from an older dist/
uv tool install '.[web]' --force
```

> Gotcha: `uv tool install --force` reuses a cached wheel if the source path
> hasn't changed. If you're running the steps by hand, the `uv cache clean`
> line is the one that's easy to skip — without it you'll keep seeing the
> "assets are not built yet" placeholder. `scripts/deploy.sh` handles this
> for you.

## Building the desktop app

DevDoctor ships an Electron desktop shell that bundles the web UI and a
standalone (PyInstaller) copy of the `devdoctor` backend, so the app runs with
no separate Python install. Packaging currently targets **macOS** and must be
run on a Mac.

```bash
cd web
bun ci
bun run electron:pack
```

`electron:pack` runs the full pipeline — build the SPA, build the backend
executable (`bun run backend:build`), verify the bundle
(`node electron/check-backend-bundle.mjs`), then `electron-builder --dir`. It
produces an unpacked, launchable `DevDoctor.app` under `web/release/` with the
backend binary embedded at `Contents/Resources/backend/devdoctor`. On first
launch DevDoctor spawns that backend, waits for `/api/health`, and loads the UI;
it also points you at **Full Disk Access** (System Settings › Privacy &
Security) so scans can reach protected folders.

### Run it, or install it locally

The build output is `web/release/mac-arm64/DevDoctor.app` (Apple Silicon;
`web/release/mac/` on Intel). Launch it in place:

```bash
open web/release/mac-arm64/DevDoctor.app
```

To install it into `/Applications` (so it appears in Launchpad and Spotlight):

```bash
cp -R web/release/mac-arm64/DevDoctor.app /Applications/
open -a DevDoctor
```

This is an **unsigned dev install**: a locally-built bundle is ad-hoc signed and
unquarantined, so it launches directly — but it is *not* the distributable
build, and copying an unsigned app into `/Applications` is a developer
convenience, not the intended install path for end users.

The unpacked `.app` is unsigned. A **signed and notarized** distributable
(`.dmg` / `.zip`) — the real install path — is deferred to
[issue #6](https://github.com/katagun/devdoctor/issues/6), which is blocked on
an Apple Developer certificate.

## Development

```bash
uv sync --extra dev
uv run pytest
uv run ruff check src tests
uv run mypy src
```

## Roadmap

The CLI and web UI ship today; the desktop app and more are on the way. See
[ROADMAP.md](ROADMAP.md) and the [issue tracker](https://github.com/katagun/devdoctor/issues).

## Changelog and releases

Notable changes are recorded in [CHANGELOG.md](CHANGELOG.md). See
[RELEASING.md](RELEASING.md) for the GitHub release process and smoke tests.

## Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for setup,
the checks CI runs, and the safety conventions to preserve. Bug reports and
feature requests go through **Issues → New issue**.

## Security

DevDoctor runs destructive commands, so please report vulnerabilities privately
rather than in a public issue. See [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
