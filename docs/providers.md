# Provider catalogue

Providers are the scanners: each one knows where one family of disk usage
lives, how big it is, and what cleanup is safe. `devdoctor providers` shows
what is registered and available on *your* machine.

Risk levels: **safe** (regenerable caches — delete freely),
**reclaimable** (rebuildable at a cost in time or bandwidth — confirm each),
**dangerous** (may hold user data — skipped unless `--allow-dangerous`).
Mixed providers carry entries at more than one level; the per-entry label
always wins.

For recursive path deletions, a Git repository or an unreadable directory
in any target makes the entire entry advice only. For example, a checkout
in Cargo’s Git cache also protects the registry files grouped with it.

## Built-in providers

| Provider | Covers | Risk |
|---|---|---|
| `uv-cache`, `pip-cache`, `poetry-cache` | Python package download caches. If `uv cache dir` cannot identify the cache, its fallback location is advice only. Under `uv run`, cleanup uses `--force` to bypass the parent lock. | safe / dangerous (unverified uv cache) |
| `npm-cache`, `pnpm-store`, `bun-cache` | JS package-manager stores | safe |
| `yarn-cache` | Yarn cache (project-local Zero-Install caches are dangerous advice instead) | safe / dangerous |
| `cargo-dependency-cache` | Cargo registry archives, sources, git checkouts | reclaimable |
| `go-caches` | Go build, test, fuzz, and module caches | safe |
| `nuget-caches` | NuGet global packages, HTTP, temp, plugin caches | safe |
| `conda-package-caches` | Conda package caches | reclaimable |
| `homebrew-downloads` | Cached Homebrew bottles | safe |
| `vscode-extension-downloads`, `cursor-extension-downloads`, `cursor-updater-cache`, `vscode-logs`, `cursor-logs` | Editor extension package downloads, Cursor's staged updates, session logs | safe |
| `pre-commit-cache`, `puppeteer-browsers`, `node-gyp-cache`, `electron-cache`, `opam-download-cache`, `google-updater-cache` | Tool download caches: hook environments, browsers, Node headers, Electron binaries, opam sources, updater downloads | safe |
| `gradle-caches` | JVM build caches | safe |
| `maven-repo` | Local Maven repository (re-downloadable artifacts) | reclaimable |
| `chrome-cache`, `firefox-cache`, `arc-browser-cache`, `vscode-cache`, `cursor-cache` | Browser and editor caches | safe |
| `slack-service-worker` | Slack cached web assets | reclaimable |
| `tiktoken-cache` | Tokenizer cache | safe |
| `nltk-data`, `spacy-cache`, `wandb-cache`, `sentence-transformers-cache`, `torch-hub-cache`, `flair-cache`, `llama-cpp-cache`, `modelscope-cache`, `helix-cache` | ML/NLP datasets and model caches | reclaimable |
| `docker` | Images, containers, and unused volumes (named volumes: dangerous; anonymous: reclaimable) | reclaimable / dangerous |
| `docker-vm-disk` | The Docker Desktop VM disk file itself | reclaimable |
| `colima-vm-disk` | Colima (Lima) VM disk images; advice only, since deleting one destroys the VM's containers and volumes | reclaimable |
| `colima-cache` | Colima's downloaded VM base images | safe |
| `rustup-toolchains`, `nvm-node-versions`, `pyenv-versions` | Installed toolchains and language versions, one entry each; advice names the tool's own uninstall command, since one may be in use and a bare delete leaves the tool's index stale | reclaimable |
| `vagrant-boxes`, `steampipe-plugins`, `docling-cache` | Downloaded boxes and plugins (advice: `vagrant box prune`, `steampipe plugin uninstall`) and Docling models | reclaimable |
| `editor-extensions` | Installed VS Code, Cursor and Windsurf extensions; advice names the editor's uninstall command | reclaimable |
| `codex-desktop-cache` (macOS) | GPU, HTTP, and code cache directories verified to rebuild in Codex desktop. Quit Codex before cleaning them. | reclaimable |
| `codex-browser-partition-cache` (macOS) | The Codex browser partition's verified `Cache_Data` path, sized for advice only | dangerous |
| `codex-desktop-artifact-sessions` (macOS) | Local `artifact-sessions` directory, sized for advice only | dangerous |
| `codex-desktop-component-data` (macOS) | Component downloads, installed Chromium components, and certificate revocation data. Advice only. | dangerous |
| `codex-desktop-update-staging` (macOS) | Sparkle's Codex update staging directory, sized for advice only | dangerous |
| `codex-cli-storage` | `computer-use`, `plugins`, `cache`, `.tmp`, `visualizations`, `shell_snapshots`, and `vendor_imports` under `CODEX_HOME` (default `~/.codex`), sized for advice only | dangerous |
| `codex-app-server-daemon-packages` | Managed daemon packages under `CODEX_HOME/packages/app-server-daemon` on macOS and Linux, sized for advice only | dangerous |
| `codex-runtime-state` | Codex's `state_5.sqlite` database and its WAL and SHM sidecars, sized as one advice-only entry on macOS and Linux | dangerous |
| `grok-build-cli-binaries` | Managed Grok Build CLI binaries under `$GROK_HOME/downloads` on macOS and Linux, sized for advice only | dangerous |
| `grok-build-runtime` | Grok Build's unpacked `$GROK_HOME/runtime` directory on macOS and Linux, sized for advice only | dangerous |
| `grok-build-bundled-skills` | Grok Build's `$GROK_HOME/bundled/skills` directory on macOS and Linux, sized for advice only | dangerous |
| `codex-runtimes-cache`, `exo-models` | Codex CLI downloaded runtimes, exo model weights | reclaimable |
| `exo-event-log` | exo's `event_log` directory on macOS and Linux, sized as one advice-only entry | dangerous |
| `git-worktrees` | Clean, integrated worktrees without nested repositories or protected ignored data. See the [safety model](safety-model.md). | reclaimable / dangerous (advice only) |
| `time-machine-local-snapshots` (macOS only) | Local snapshots; one all-but-newest bundle plus per-snapshot entries | reclaimable |
| `node-project-dependencies` | `node_modules` under common code roots | reclaimable |
| `cargo-targets` | Cargo workspace `target/` build dirs | reclaimable |
| `terraform-workspaces` | The provider plugins and modules in each workspace's `.terraform` (re-downloaded by `terraform init`; the selected workspace and backend settings are left alone); the scan measures the plugin copies a shared `TF_PLUGIN_CACHE_DIR` would collapse | reclaimable |
| `python-venvs` | Virtualenvs (rebuildable with `uv sync` / `pip install -r`) | reclaimable |
| `tox-nox-environments` | Generated tox/nox test environments | safe |
| `conda-environments` | Non-base Conda environments (may hold your work) | dangerous |
| `xcode-development-data` (macOS only) | Derived data, device support, archives, unavailable simulators | reclaimable |
| `coresimulator-caches` (macOS only) | The iOS Simulator's dyld shared caches, rebuilt on the next simulator boot | reclaimable |
| `android-sdk-storage`, `android-project-builds` | SDK system images, emulator storage, Gradle build dirs | reclaimable |
| `ollama`, `huggingface-hub`, `lm-studio-models`, `gpt4all-models`, `jan-models`, `msty-models`, and other `*-models` / `*-cache` AI providers | Local model weights and inference caches | reclaimable |
| `codex-sessions`, `claude-code-sessions` | Agent transcripts grouped into age buckets (under 30 days, 30 to 90, 90 to 180, 180 to 365, over a year); a bucket untouched for the retention floor (90 days, `DEVDOCTOR_SESSION_RETENTION_DAYS`, never under 30) is offered one session at a time, younger buckets are shown and never offered | reclaimable / dangerous |
| `openclaw-gateway-logs` | Gateway service logs, dated structured logs, and numbered archives in known OpenClaw log directories. Advice only. | dangerous |
| `openclaw-node-compile-cache` | OpenClaw's state-directory and namespaced Node compile caches on macOS and Linux, sized for advice only | dangerous |
| `openclaw-npm-plugin-packages` | OpenClaw's managed npm plugin packages and dependencies on macOS and Linux, sized for advice only | dangerous |
| `openclaw-sessions` | Session history, reset archives and deleted archives by age, plus indexes and agent databases. Advice only. | dangerous |
| `openclaw-task-runs` | Task run database and its WAL and SHM files per OpenClaw profile. Advice only. | dangerous |
| `openclaw-transcript-backups` | OpenClaw's legacy transcript-repair backups, one advice-only entry per agent's sessions directory | dangerous |
| `opencode-sessions` | OpenCode's session database with read-only age counts from the legacy `session` or newer `session_v2` table | dangerous |
| `opencode-bin-cache` | OpenCode cached tools under `opencode/bin` in the XDG cache directory. Advice only. | dangerous |
| `opencode-logs` | OpenCode diagnostic logs, sized for advice only on macOS and Linux | dangerous |
| `large-files` | Unusually large files anywhere scanned — user data until you say otherwise | dangerous |
| `downloads` | `~/Downloads` | dangerous |

Project discovery (`node-project-dependencies`, `cargo-targets`,
`terraform-workspaces`, `git-worktrees`, `android-project-builds`) is bounded to common code roots
or the colon-separated paths in `DEVDOCTOR_PROJECT_ROOTS`.

The Codex desktop cache list covers `GraphiteDawnCache` and five directories
under `Default` in `~/Library/Application Support/Codex`, plus `Cache` and
`Code Cache` in `~/Library/Caches/Codex/Default`. Codex desktop
26.1120.50957 recreated files in these directories after they were moved aside
and the app was restarted in an isolated profile.

`codex-desktop-component-data` measures these directories under
`~/Library/Application Support/Codex` as separate advice-only entries. Leave
them for Codex to manage.

- `component_crx_cache`
- `CertificateRevocation`
- `WasmTtsEngine`
- `WidevineCdm`
- `OnDeviceHeadSuggestModel`

The Codex CLI provider reports each directory separately. Visualizations can
contain saved work, and shell snapshots can contain shell settings. DevDoctor
measures these directories without reading file contents or offering deletion. The
`.tmp` directory can contain bundled plugin data, marketplace files, and locks.
Use `codex plugin remove` to uninstall an individual plugin.

[v0.2.0](https://github.com/katagun/devdoctor/releases/tag/v0.2.0) introduced
the CLI storage, desktop cache, and artifact session providers.

```bash
devdoctor providers
devdoctor scan --provider codex-cli-storage --json
# macOS
devdoctor scan --provider codex-desktop-cache,codex-desktop-artifact-sessions --json
devdoctor scan --provider codex-desktop-component-data --json
```

Run `devdoctor scan --provider codex-browser-partition-cache --json` to measure
`~/Library/Caches/Codex/Default/Partitions/codex-browser-app/Cache/Cache_Data`.
The provider reports only this directory and skips paths redirected by
symlinks. The entry is advice-only. A signed-out isolated launch recreated the
directory. Offering cleanup would require confirming both the rebuild and successful
navigation after restart in the same signed-in isolated profile.

Run `devdoctor scan --provider codex-desktop-update-staging --json` to measure
`~/Library/Caches/com.openai.codex/org.sparkle-project.Sparkle/Installation`.
The entry reports disk usage as advice only because Sparkle may be preparing an
update. With Codex active, open its app menu in the macOS menu bar and choose
**Check for Updates**. Follow the prompt when you are ready to install and
restart. See [OpenAI's desktop update instructions](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex).

Run `devdoctor scan --provider codex-app-server-daemon-packages --json` to
measure the managed daemon package store under `CODEX_HOME/packages/app-server-daemon`
(default `~/.codex/packages/app-server-daemon`). The provider counts installed
releases once and skips the `current` selection symlink. It reports one
advice-only entry. Codex manages the packages used to start the daemon.
[Codex daemon package layout](https://github.com/openai/codex/blob/main/codex-rs/app-server-daemon/README.md)

Run `devdoctor scan --provider codex-runtime-state --json` to measure
`state_5.sqlite` and its `-wal` and `-shm` files. The provider measures
allocated disk space from file metadata. Codex manages the database and its
sidecars, which hold resumable runtime state.

DevDoctor looks for the top-level `sqlite_home` setting in Codex's user
`config.toml`, then checks `CODEX_SQLITE_HOME`, then uses `CODEX_HOME`
(default `~/.codex`). Relative config paths are based on the config file's
directory. Relative environment overrides are based on the scan's working
directory. See [Codex's SQLite configuration](https://github.com/openai/codex/blob/main/codex-rs/config/src/config_toml.rs).

Use `devdoctor scan --provider openclaw-gateway-logs --json` to check OpenClaw
log usage. The provider looks in `logs/` under `OPENCLAW_STATE_DIR` or the
standard state and profile directories under `OPENCLAW_HOME` or your home.
On macOS it also checks `~/Library/Logs/openclaw`. Gateway stdout and stderr
can stay open for writes. OpenClaw manages size-based rotation for its
structured logs. See [OpenClaw logging](https://docs.openclaw.ai/logging).

Run `devdoctor scan --provider openclaw-node-compile-cache --json` to measure
OpenClaw's Node compile caches. For the older layout, DevDoctor checks
`tmp/node-compile-cache` under `OPENCLAW_STATE_DIR` when set or under the
`.openclaw` and `.openclaw-*` directories in `OPENCLAW_HOME` or your home
directory. For the worker cache, it checks `node-compile-cache/openclaw` under
the OS temporary directory. When `NODE_COMPILE_CACHE` is set, the worker cache
scan uses only the `openclaw` subtree of that directory. Each cache is
advice-only. [OpenClaw compile-cache documentation](https://docs.openclaw.ai/help/environment#temporary-compile-cache)

Run `devdoctor scan --provider openclaw-npm-plugin-packages --json` to measure
OpenClaw's managed `npm/` store. DevDoctor uses `OPENCLAW_STATE_DIR` when set
or checks `.openclaw` and `.openclaw-*` under `OPENCLAW_HOME` or your home
directory. One advice-only entry per store includes the legacy shared
`npm/node_modules` and current per-plugin projects under `npm/projects`.
Files shared by hard links within a store are counted once. Generic project
dependency cleanup skips the managed stores because OpenClaw loads plugins from
them. [OpenClaw plugin dependency resolution](https://docs.openclaw.ai/plugins/dependency-resolution)

Run `devdoctor scan --provider openclaw-sessions --json` for a metadata-only
inventory under `OPENCLAW_STATE_DIR` or the standard `.openclaw` and
`.openclaw-*` profiles under `OPENCLAW_HOME` or your home directory.

- **History** groups each transcript with its adjacent trajectory and pointer
  files by their newest modification time. DevDoctor never follows pointers.
- **Reset and deleted archives** appear separately. Renaming a file can
  preserve an old modification time, so the age bucket and `--older-than`
  use the later of the UTC archive timestamp and the newest related write.
- **Indexes and databases** include `sessions.json` and
  `agent/openclaw-agent.sqlite` with its WAL and SHM files. Database sizes
  can include other agent state.

**Review retention in OpenClaw.** DevDoctor suggests a dry run for the matching
profile and agent where possible. For example, to inspect the `work` agent
in the `study` profile, run the following in the same OpenClaw environment.

```bash
openclaw --profile study sessions cleanup --dry-run --agent work
```

Check the reported store and each planned action. A zero count can mean
the selected store differs from the files on disk. OpenClaw can protect
active work, pinned sessions and external conversation threads. Behavior
depends on the installed version and store format. In isolated tests,
`--active-key` kept an old cron session out of age pruning in 2026.12.10
with SQLite, while 2026.5.7 still proposed pruning it in a legacy store.

DevDoctor never runs this command or offers deletion for OpenClaw sessions.
`DEVDOCTOR_SESSION_RETENTION_DAYS` does not change that. See
[OpenClaw session storage](https://docs.openclaw.ai/concepts/session)
and [session maintenance](https://docs.openclaw.ai/cli/sessions).

Run `devdoctor scan --provider openclaw-task-runs --json` to measure
`tasks/runs.sqlite` in the same OpenClaw profiles. Each entry includes the
database and its regular `-wal` and `-shm` files. DevDoctor reads only file
metadata, skips orphan sidecars and leaves task state to OpenClaw.

Run `devdoctor scan --provider openclaw-transcript-backups --json` to measure
files named `<session>.jsonl.bak-<pid>-<timestamp>` in the standard
`agents/<agent>/sessions` layout. The provider uses `OPENCLAW_STATE_DIR`
when set, or checks `.openclaw` and `.openclaw-*` under `OPENCLAW_HOME`
or your home directory. It reports only the repair copies. OpenClaw saves
original conversation data in these copies when it repairs a transcript,
so the provider offers advice only. [OpenClaw's transcript repair](https://github.com/openclaw/openclaw/blob/v2026.5.7/src/agents/session-file-repair.ts)

## Check Grok Build CLI binaries

Run `devdoctor scan --provider grok-build-cli-binaries --json` to measure
versioned `agent-host` binaries installed in `~/.grok/downloads` or
`$GROK_HOME/downloads` when `GROK_HOME` is set. The scan reports one
advice-only entry per physical binary. It skips symlinked launchers such as
`grok`, `agent-host`, and `cursor-agent`, which can point to the same file.
Leave installed versions for Grok Build to manage.
[Grok Build CLI](https://docs.grok.com/build/whats-new)

## Check the Grok Build runtime

Run `devdoctor scan --provider grok-build-runtime --json` to measure the
unpacked runtime under `~/.grok/runtime` or `$GROK_HOME/runtime` when
`GROK_HOME` is set. DevDoctor reports one advice-only entry for this directory.
The `grok-build-cli-binaries` provider reports the installed CLI binaries in
`downloads` separately. Leave the unpacked files for Grok Build to manage.

## Check Grok Build bundled skills

Run `devdoctor scan --provider grok-build-bundled-skills --json` to measure
`~/.grok/bundled/skills` or `$GROK_HOME/bundled/skills` when `GROK_HOME`
is set. DevDoctor reports one advice-only entry for this directory. It skips
symlink redirects and leaves user-installed and workspace skills outside this
provider's scope. Leave bundled skills for Grok Build to manage.

## Check OpenCode diagnostic logs

Run `devdoctor scan --provider opencode-bin-cache --json` to measure only
`$XDG_CACHE_HOME/opencode/bin` (default `~/.cache/opencode/bin`). The
provider skips symlinked `opencode` and `bin` directories and offers advice only.

Run `devdoctor scan --provider opencode-logs --json` to measure current and
legacy diagnostic logs. The provider checks
`~/.local/share/opencode/log` by default and `$XDG_DATA_HOME/opencode/log`
when `XDG_DATA_HOME` is set. It measures `opencode.log`, channel-specific
`opencode-*.log` files, and older dated logs and `dev.log`. OpenCode can
write to these files while running, so the provider offers advice only.
[OpenCode troubleshooting](https://opencode.ai/docs/troubleshooting/)

## Check exo event logs

Run `devdoctor scan --provider exo-event-log --json` to measure exo's
`event_log` directory as one advice-only entry. Leave the logs for exo
to manage.

- If `EXO_HOME` is set, use `$EXO_HOME/event_log`. Relative `EXO_HOME`
  values are interpreted from your home directory.
- On macOS, the default is `~/.exo/event_log`.
- On Linux, the default is `~/.local/share/exo/event_log`. If
  `XDG_DATA_HOME` is set, use `$XDG_DATA_HOME/exo/event_log`.

See [exo's data paths](https://github.com/exo-explore/exo/blob/main/src/exo/shared/constants.py).

## Platform notes

- The Codex desktop, Time Machine snapshot, and Xcode providers need macOS.
- Providers report *unavailability* instead of failing: a missing binary or a
  wrong platform shows up in `devdoctor providers` and in the report's
  `diagnostics`, never as a crash.
- Entries DevDoctor cannot measure (e.g. snapshot sizes macOS does not
  disclose) are still offered with unknown size rather than hidden.

## Adding coverage

New coverage lands as a provider with a name, a family, a risk, and an
availability check — see `src/devdoctor/providers/` and
`src/devdoctor/data/paths.yaml`. Add its row to this catalogue and the rendered
HTML and rebuild the docs bundle. See the [contributor checks](../CONTRIBUTING.md#before-you-open-a-pull-request).
