# Contributing to DevDoctor

Thanks for helping improve DevDoctor — a local developer-workstation resource
manager for macOS and Linux. This guide covers how to get set up, the checks
your change needs to pass, and the conventions the project follows.

The product is **DevDoctor**. The Python distribution and CLI are named
`devdoctor` and are distributed through this repository and GitHub Releases.

## Getting set up

DevDoctor uses [uv](https://docs.astral.sh/uv/) for Python and
[Bun](https://bun.com/docs/installation) for the web UI. Use Node 24 for web
checks to match CI.

```bash
# Python: install the project with dev + web extras into a managed venv
uv sync --extra dev --extra web

# Web UI (optional — only if you touch web/)
(cd web && bun ci)
```

Run the tool from the source tree:

```bash
uv run --no-sync devdoctor scan
uv run --no-sync devdoctor serve  # local web UI
```

## Before you open a pull request

Run these checks from the repository root before opening a pull request.

```bash
# Python
uv run --extra dev --extra web ruff check src tests      # lint
uv run --extra dev --extra web ruff format --check src tests
uv run --extra dev --extra web mypy                        # types (strict)
uv run --extra dev --extra web pytest                      # tests

# Documentation bundle, also checked by pytest
uv run --no-sync python scripts/build_llms_full.py --check

# Web (only if you changed web/)
cd web
bun run lint
bun run typecheck
bun run test
bun run build
bun run test:e2e   # builds, then runs Playwright against a hermetic `devdoctor serve`
```

Use `bun run typecheck` to run the TypeScript 7 compiler. The build uses the
same command. The `typescript-native` alias installs TypeScript 7 alongside
TypeScript 5, whose JavaScript API is still needed by `typescript-eslint` and
`openapi-typescript`. Both packages provide a `tsc` binary, so the script
selects the compiler explicitly.

The end-to-end suite builds a throwaway home under the OS temp directory and
starts the server with only the fixture environment and an isolated `PATH`.
It needs the Python `web` extra and, once, `bun run playwright install chromium`.

When adding or changing a provider, verify its availability with
`devdoctor providers` and inspect `devdoctor scan --provider <id> --json`.
Check the paths, risk, and typed actions. Update `docs/providers.md` and its
rendered counterpart `site/docs/providers.html`, then regenerate the bundle
with `uv run --no-sync python scripts/build_llms_full.py`.

A pre-commit hook config is included; enable it with
`uv run --extra dev pre-commit install` to catch lint/format issues before you
commit.

### Testing coding agents

The default pytest suite runs the terminal reference against the installed
CLI and a temporary local server. CI requires 100% line and branch coverage
for the Python package and the portable skill's diagnostic script.

The [client pilot](tests/agent_pilot/README.md) runs the same workflow through
real Codex, Claude Code, OpenCode and Pi binaries with scripted model responses.
Run it explicitly when changing skill discovery, redaction or review links.

### Measuring scan time

A scan's time is almost entirely directory sizing, so it grows with every
provider that finds more bytes (#92). Two rules keep it in check:

- Size directories through `devdoctor.sizer`. A provider with several
  directories calls `size_many(paths)` once instead of sizing them in a loop.
  Every walk runs on one shared pool of four: fewer leaves the disk idle, more
  made the same trees slower to size on APFS.
- Measure before and after. `uv run python scripts/bench_sizer.py` compares one
  walk at a time with the pool, on synthetic trees or on directories you name,
  and fails if the totals differ. The script's docstring shows how to rank the
  providers of a real scan by duration.

Sizes are never cached between scans. A directory's modification time does not
change when a file deep inside it does, so no cheap key can prove a cached size
is still right, and accurate sizes are the point of the tool.

## Conventions

- **Presentation observes, never decides.** `cleanup.iter_cleanup_events` is the
  one state machine; the CLI presenter and the web runner only observe its
  events (`on_event`) and answer its prompts. Output code lives in
  `rendering.py`, never in `cleanup.py`.
- **Tests are required** for behavior changes and bug fixes. The suite is the
  contract — a fix without a regression test can silently come back.
- **Match the surrounding code.** Keep comments to constraints and intent the
  code can't express, not narration.
- **Types are strict.** `mypy --strict` runs over `src/`; keep it green.
- **Small, focused commits** with a clear message describing the *why*.

## The safety model (please preserve it)

DevDoctor runs destructive commands, so the safety guarantees are load-bearing.
If your change touches discovery, recipes, or cleanup, keep these intact:

- `clean` defaults to **preview only** — no prompts, no shell calls.
- Entries are labelled **safe / reclaimable / dangerous**; dangerous entries are
  skipped unless the user passes `--allow-dangerous`.
- Commands run as **argv lists, never through a shell**, and paths are quoted.
- `recipe` and the generated script keep every destructive line **commented
  out** and free of injectable content.
- Prefer marking a path **dangerous** over risking user data when a directory
  mixes cache with real data (uploads, chat history, generated output).
- **An entry is as young as the youngest thing it deletes.** `--older-than`
  judges an entry by its `mtime`. An entry that stands for several objects, such
  as the Time Machine bundle, takes the newest of them, or an age filter will
  offer it while it deletes things the filter excluded.

## Reporting bugs and requesting features

Use the issue templates: **Issues → New issue → Bug report / Feature request**.
For anything security-sensitive, see [SECURITY.md](SECURITY.md) — please do not
open a public issue for vulnerabilities.

## License

By contributing, you agree that your contributions are licensed under the
project's [MIT License](LICENSE).
