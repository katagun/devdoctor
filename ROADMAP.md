# DevDoctor Roadmap

DevDoctor is pre-1.0. The **CLI and local web UI are available from the
repository and GitHub Releases**. This roadmap summarizes what's available
and what's planned.
The backlog lives in [GitHub Issues](https://github.com/katagun/devdoctor/issues).

## Recently shipped

- **Workstation reliability** — exact cleanup previews track the finding
  selected during diagnosis. Cleanup rechecks deletion targets, keeps output
  bounded and measures free space on the target filesystem. Partial memory
  reports identify missing data. Desktop sessions can restart after an
  unexpected backend exit without replaying actions.
  ([#268](https://github.com/katagun/devdoctor/pull/268),
  [#270](https://github.com/katagun/devdoctor/pull/270),
  [evaluation results](tests/agent_pilot/WORKSTATION.md))

- **Cleanup recovery** — disk cleanup runs one job at a time across local
  processes. History shows interrupted jobs and their known results. Scans
  that overlap cleanup no longer save stale snapshots.
  ([#253](https://github.com/katagun/devdoctor/pull/253),
  [#257](https://github.com/katagun/devdoctor/pull/257))

- **Agent diagnosis** — run `devdoctor diagnose --json` for a compact disk
  report or install the optional experimental MCP server for five read-only
  tools. ([#246](https://github.com/katagun/devdoctor/pull/246))

- **Automation** — discover commands with `devdoctor capabilities --json`
  and inspect the local API at `/openapi.json`. [The agent guide](docs/agents.md)
  covers cleanup previews, explicit approvals and job results.
  ([#241](https://github.com/katagun/devdoctor/pull/241))

- **Agent storage** — scans now report OpenClaw task databases, OpenCode
  cached tools, and Codex visualizations, shell snapshots and imported
  resources. All are advice only. ([#83](https://github.com/katagun/devdoctor/issues/83))

- **Duplicate files** — a separate, read-only search compares large files
  in personal folders and project trees. Review matches in the CLI or on Disk.
  ([#90](https://github.com/katagun/devdoctor/issues/90))
- **Storage growth** — the Snapshots page ranks increases and flags caches
  that repeatedly shrink and refill.

- **OpenClaw retention review** — session history, reset archives and
  deleted archives have separate age groups. DevDoctor suggests an OpenClaw
  dry run for the matching profile and agent. Session protections vary by
  OpenClaw version and store format, so all entries remain advice only.

- **Codex desktop storage on macOS** — sizes local artifact sessions as advice
  only and offers cleanup for six caches verified to rebuild on restart.
  ([#186](https://github.com/katagun/devdoctor/pull/186))
- **Agent and editor caches** — VS Code and Cursor extension downloads and
  logs, Cursor's staged updates, Codex CLI runtimes, and exo models. Installed
  extensions for VS Code, Cursor, and Windsurf come with uninstall guidance.
  ([#148](https://github.com/katagun/devdoctor/pull/148))
- **Agent session retention** — Codex and Claude Code transcripts are grouped
  by age, with cleanup offered for sessions past the retention threshold
  (90 days by default). Codex's SQLite indexes and logs are sized for advice,
  and OpenCode's database is sized and queried read-only for session counts.
  ([#84](https://github.com/katagun/devdoctor/issues/84))
- **More developer caches and toolchains** — pre-commit, Puppeteer, node-gyp,
  Electron, opam, Docling, and others. Installed rustup toolchains, nvm and
  pyenv versions, Vagrant boxes, and Steampipe plugins come with tool-specific
  removal guidance. ([#88](https://github.com/katagun/devdoctor/issues/88))
- **Terraform workspaces** — scans measure duplicate provider binaries and
  recommend `TF_PLUGIN_CACHE_DIR`. Cleanup offers the downloadable plugins and
  modules and preserves the selected workspace and backend settings.
  ([#82](https://github.com/katagun/devdoctor/issues/82),
  [#182](https://github.com/katagun/devdoctor/pull/182))
- **Cleanup results and timeouts** — the web summary shows the measured
  change in free space. Cleanup records partial results after an interruption,
  and stalled provider and cleanup commands time out.
  ([#160](https://github.com/katagun/devdoctor/pull/160),
  [#180](https://github.com/katagun/devdoctor/pull/180),
  [#182](https://github.com/katagun/devdoctor/pull/182))
- **Colima** — `colima-vm-disk` reports Lima disk images against what they
  reserve and gives `colima stop` / `colima delete` guidance instead of a raw
  delete; `colima-cache` offers the downloaded base images.
  ([#85](https://github.com/katagun/devdoctor/issues/85))
- **The web Disk page filters by age and states its coverage** — "untouched
  for" chips are the web form of `scan --older-than`, and the totals row says
  how much of the volume an unfiltered scan accounts for.
- **`uv cache clean` no longer hangs under `uv run`** — the parent uv process
  holds the cache lock; the provider detects it and forces past it.
  ([#127](https://github.com/katagun/devdoctor/issues/127))
- **Coverage** — every unfiltered scan says how much of the volume's used space
  it accounts for, and `scan --coverage` lists the largest directories no
  provider claims. When one child directory holds at least 80% of a listed
  directory's bytes, the report drills down to show where the space is used.
  ([#81](https://github.com/katagun/devdoctor/issues/81),
  [#183](https://github.com/katagun/devdoctor/pull/183))
- **Sparse images** — a VM disk such as `Docker.raw` is reported by what it
  occupies, with a note on what it reserves; the gap is never offered as
  reclaimable. ([#86](https://github.com/katagun/devdoctor/issues/86))
- **Age** — `--older-than` on `scan` and `clean`, and `scan --sort age`; an
  entry is as young as the youngest thing it would delete.
  ([#89](https://github.com/katagun/devdoctor/issues/89))
- **Faster scans** — sizing walks a few trees at a time on one shared pool,
  `--provider` decides what runs, and a wedged Docker daemon cannot hang a
  scan. Reference machine: 160 s to 51 s.
  ([#92](https://github.com/katagun/devdoctor/issues/92))
- **Time Machine local snapshots** — one all-but-newest bundle plus
  per-snapshot entries, with a generic `covers` rule for bundles.
  ([#124](https://github.com/katagun/devdoctor/issues/124))
- **Docs and the agent contract** — a tutorial, CLI and web references, the
  safety model, an FAQ, and `llms.txt` / `llms-full.txt` for agents.
  ([#125](https://github.com/katagun/devdoctor/issues/125))
- **`clean --execute` shows its plan** — itemised plan, per-entry results
  with the failing command's error, a measured summary, and a `history` log
  shared with the web UI. ([#126](https://github.com/katagun/devdoctor/issues/126))
- **Git worktrees** — finds the worktrees agents leave behind, proves which
  are integrated and clean, and offers only those for removal.
  ([#79](https://github.com/katagun/devdoctor/issues/79))
- **Provider architecture** — explicit footprint / reclaimable / shared bytes,
  typed cleanup actions, stable provider IDs and families, deterministic
  hard-link accounting; then JavaScript, Go and Rust, Xcode and Android, and
  Conda / NuGet / tox providers on top of it.
  ([#69](https://github.com/katagun/devdoctor/issues/69)–[#76](https://github.com/katagun/devdoctor/issues/76))
- **Public launch, security review, CI hardening** — renamed to `devdoctor`,
  MIT-licensed, a [landing page](https://sysaidmin.com/), fixes for a snapshot
  path traversal and command injection into the recipe script, and SHA-pinned
  Actions with CodeQL and Dependabot.

## Next for disk coverage

- **Remaining agent and editor storage** — measure Cursor's `Code Cache`,
  agent data and Windsurf desktop storage on active installations. Confirm
  that the Codex browser cache rebuilds and navigation still works in a
  signed-in test profile before offering cleanup.
  ([#83](https://github.com/katagun/devdoctor/issues/83))

## Release work

- **Code-signing & notarization** for the macOS desktop build, so it installs
  cleanly past Gatekeeper. ([#6](https://github.com/katagun/devdoctor/issues/6))
- **Choose a PyPI distribution name.** GitHub Releases remains the install
  source while the `devdoctor` name is used by another PyPI project.
  ([#7](https://github.com/katagun/devdoctor/issues/7))

## Principles that won't change

Whatever ships, the safety model stays: preview-first cleanup, explicit
safe/reclaimable/dangerous labels, no shell execution, and no telemetry —
everything runs locally. See the [README](README.md) and
[CONTRIBUTING.md](CONTRIBUTING.md).

---

Have a request or found something missing? Open an
[issue](https://github.com/katagun/devdoctor/issues/new/choose).
