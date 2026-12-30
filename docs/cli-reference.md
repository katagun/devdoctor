# CLI reference

The `devdoctor` CLI. Global flag: `-v` / `--verbose` (debug logging to
stderr). All sizes accept suffixes like `100M`, `2G`.

## Machine-readable commands

Use `devdoctor capabilities --json` for the installed command tree. Add `--json`
to a command to read its result from stdout. Common input and operation errors
return `error.code` and `error.message`. Check the exit status as well.

```bash
devdoctor disk-usage --json
devdoctor dashboard --json
devdoctor snapshots --kind manual --json
devdoctor snapshots "$NAME" --json
devdoctor timeline --limit 20 --json
devdoctor settings --json
```

The dashboard shows a cached web scan or null. The timeline combines audits
and disk snapshots. Use `history JOB_ID --json` for one cleanup. Settings are
read-only without arguments. Supplying `--storage-backend sqlite` or
`--storage-backend filesystem`, `--sqlite-path` or `--data-dir` persists
changes. Restart any running server to pick up CLI configuration changes.

## Memory

```bash
devdoctor memory scan --json
devdoctor memory providers --json
devdoctor memory sources --json
devdoctor memory history --json
devdoctor memory snapshot --note before --json
devdoctor memory snapshots --json
devdoctor memory snapshots "$NAME" --json
devdoctor memory diff --from "$BEFORE" --to "$AFTER" --json
devdoctor memory workloads --json
devdoctor memory plan --workload-id "$WORKLOAD" --json
```

Add `--record` to save a scan observation. Repeat `--provider` to scope a scan,
snapshot or plan. For a custom workload use `--custom-required-bytes` in place
of `--workload-id`. After the user reviews one suggested action, pass its JSON
object to `devdoctor memory action --action "$ACTION" --confirm --json`.
Unsupported or failed actions return status 2.

## `devdoctor diagnose` — compact disk report

Run `devdoctor diagnose --json` in the affected workspace. Without `--json`
the same object is pretty-printed. The command reads configured providers
without writing a snapshot or running cleanup. Schema version 1 includes
`workspace_free_bytes`, counts and up to two findings per kind. Each group
prioritizes the workspace volume, then the largest measured footprints.

- `review` entries may have a reclaim estimate. A null estimate means unknown.
  A non-null `review_id` identifies a finding for exact local review.
- `advice-only` and `restricted` entries have no reclaim estimate.
- `partial` indicates diagnostics, skipped paths or missing volume information.
  `unavailable` reports a failed scan. Check `status` even on a zero exit.
- Provider IDs are hidden when `DEVDOCTOR_PATHS_YAML` is set. File paths,
  labels, actions and diagnostic messages stay local.

## `devdoctor scan` — read-only inventory

Prints a Rich table of all known caches, sorted by size. Never deletes
anything. Prefer `--json` when piping or capturing (the table truncates).

```bash
devdoctor scan
devdoctor scan --json                # structured Report JSON to stdout
devdoctor scan --min-size 100M       # hide entries below this size
devdoctor scan --risk safe,reclaimable   # include only these risks
devdoctor scan --provider docker     # run only these providers
devdoctor scan --older-than 6mo      # only entries untouched for that long
devdoctor scan --sort age            # longest untouched first (default: size)
devdoctor scan --coverage            # also list what no provider accounts for
```

`--risk` accepts `safe`, `reclaimable`, `dangerous`, repeatable or
comma-separated.

`--provider` is repeatable or comma-separated and decides what runs: the other
providers are never started, so a scoped scan takes as long as its providers
do. An unknown name is an error; `devdoctor providers` lists them.

`--older-than` takes whole hours, days, weeks, months (30 days) or years:
`12h`, `90d`, `2w`, `6mo`, `1y`. Age is the newest modification of anything inside
the entry, not of the directory itself, whose own timestamp does not move when
a file deep inside changes. For a git worktree it is the last commit on its
branch; for the Time Machine bundle, the youngest snapshot it deletes. Entries whose age is unknown are
left out, because "old enough" has to be shown, not assumed. The table's `Age`
column shows the same figure.

Every unfiltered scan ends with a coverage line: how much of the used space on
the volume holding your home directory the scan accounts for. Only entries
with measured paths on that filesystem contribute to its coverage. A scan reports
what its providers know about, which is rarely most of the disk, and the line
says so instead of letting the total read as "that is all there is".
`--coverage` goes further: it sizes the home directory outside every classified
path and lists up to ten unclassified directories. It starts three levels
deep and drills down when a single child accounts for at least 80% of a row's
bytes. It needs an unfiltered scan and reports how many paths could not be read.

### `scan --json` contract

Top-level object:

| Key | Meaning |
|---|---|
| `schema_version`, `kind` | Report format version and kind |
| `scanned_at`, `started_at`, `duration_ms` | Timing |
| `hostname`, `platform` | Where the scan ran |
| `note` | Snapshot note, if any |
| `total_bytes`, `total_footprint_bytes`, `total_reclaimable_bytes`, `total_shared_bytes` | Totals (see [FAQ](faq.md#how-does-devdoctor-measure-space) for footprint vs. reclaimable vs. shared) |
| `unknown_reclaimable_entries` | Entries whose reclaim is unknown |
| `entry_count` | Number of entries |
| `per_provider` | Per-provider totals: `name`, `bytes`, `entries`, `duration_ms`, `footprint_bytes`, `reclaimable_bytes`, `shared_bytes` |
| `entries` | One object per entry (omitted for auto snapshots) |
| `diagnostics` | Unreadable paths and provider warnings |
| `coverage` | `used_bytes`, `classified_bytes`, `ratio`; with `--coverage` also `unclassified` (`path`, `bytes`, `files_only`) and `skipped`. `null` on a filtered scan |

Each entry carries `provider`, `id`, `path` (may be `null`), `label`,
`size_bytes`, `footprint_bytes`, `reclaimable_bytes`, `shared_bytes`,
`apparent_bytes` (the files' summed lengths where measured, else `null`; far
above the footprint for a sparse VM disk image, and never reclaimable),
`risk` (`safe` / `reclaimable` / `dangerous`), `recipe` (shell lines for the
recipe script), `actions` (typed cleanup actions), plus file metadata
(`uid`, `gid`, `mode`, `owner`, `group`, `perms`) and `mtime`.

## `devdoctor duplicates` — review identical files

```bash
devdoctor duplicates
devdoctor duplicates --min-size 100M --json
```

The default minimum is 50 MB (50,000,000 bytes). The search checks Desktop,
Documents, Downloads, Movies, Music, Pictures, Videos and common project
folders such as `~/projects`, `~/code` and `~/github`. It skips hidden paths,
symlinks, app and media libraries, common cache directories, build output
and `node_modules`. It reads file contents locally only for equal-size
candidates, compares full SHA-256 hashes and counts hard-linked names once.
Files that change during comparison, have no allocated storage or cannot be
read are skipped.

Each JSON group contains `paths`, `size_bytes` per copy and `repeated_bytes`
for copies beyond one. Shared storage can reduce actual savings. The report
also includes total repeated bytes, the minimum size, files hashed, skipped
count and `dangerous` risk. Results are for manual review only. They never
enter snapshots, scan totals or cleanup plans.

## `devdoctor clean` — preview by default, act with `--execute`

```bash
devdoctor clean                      # preview only, no prompts or cleanup
devdoctor clean --execute            # plan prints, per-entry prompts, one confirmation, then runs
devdoctor clean --execute --yes-safe # safe entries need no per-entry prompt
devdoctor clean --execute --yes-safe --yes   # unattended: plan still prints, no confirmation
devdoctor clean --execute --risk safe --provider uv-cache   # scope a run
devdoctor clean --execute --allow-dangerous  # include dangerous entries (explicit opt-in)
```

| Flag | Effect |
|---|---|
| `--execute` | Actually run. Without it: preview only. Refuses without `--yes` when stdin is not a terminal. |
| `--yes-safe` | Auto-approve `safe` entries; reclaimable entries require approval. |
| `--yes` | Confirm the final plan. Entry approvals still apply. |
| `--risk` | Include only these risks (`safe`, `reclaimable`, `dangerous`; repeatable or comma-separated). |
| `--provider` | Run only these providers (repeatable or comma-separated). |
| `--older-than` | Include only entries untouched for at least this long (`12h`, `90d`, `2w`, `6mo`, `1y`). |
| `--allow-dangerous` | Offer dangerous entries too; otherwise skipped. Never pass without explicit user say-so. |

During a run each entry prints one line: `✓` done, `✗` failed (with the
command's error), `-` skipped (with reason), `·` advice-only. The summary
separates the estimate from the change in free space on the selected
filesystem. Mixed or unidentifiable targets have no single comparable
delta. Their readings are null and no snapshot warning is inferred. Other
activity on the same filesystem can affect the readings. Covering entries (e.g. the Time Machine all-but-newest bundle)
are prompted before the entries they cover: approving the bundle resolves
the covered entries as skipped without further prompts.

## Exact cleanup selection

Repeat `--entry-id ID` to select scan entries. Preview with `clean --json`.
The response includes `plan` with typed actions, `skipped`, `requires_approval`
and `plan_id`. For a reviewed run, repeat the same selection and flags, add
`--plan-id PLAN`, `--approve ID` for each required approval, and
`--execute --yes --json`. A missing entry, changed plan or incomplete set
of approvals stops a run bound to the preview. See the agent guide for examples.

JSON execution prints an audit. Exit status 2 can indicate a usage error or
failed cleanup. Status 3 indicates unanswered entries in an unbound run and
130 indicates interruption. Some actions may already have completed.

## `devdoctor recipe` — reviewable cleanup script

Emits a shell script with **every line commented out** — review, uncomment
what you want, run it yourself.

```bash
devdoctor recipe                     # all providers, to stdout
devdoctor recipe --provider ollama   # one provider
devdoctor recipe -o /tmp/cleanup.sh  # write to file
```

## `devdoctor snapshot` / `devdoctor diff` — track usage over time

```bash
devdoctor snapshot --note "before cleanup"
devdoctor diff                       # latest two snapshots
devdoctor diff --to live             # last snapshot vs. current disk state
```

The CLI and the web UI share one snapshot store and one history log.

## `devdoctor history` — past cleanup runs

```bash
devdoctor history                    # past runs, newest first
devdoctor history 1                  # the newest run, entry by entry
```

## `devdoctor task-disk` — measure disk change during a task

Capture a baseline before the task and compare from the same workspace.
Within a Git checkout, DevDoctor uses the top of the current worktree and
requires Git 2.36 or newer to list linked checkouts. Add `--worktree` for each linked checkout you want to measure separately.

```sh
BASELINE=$(devdoctor task-disk baseline --worktree ../my-task-worktree)
# Run the task, then compare.
devdoctor task-disk compare --from "$BASELINE"
devdoctor task-disk compare --from "$BASELINE" --json
devdoctor task-disk compare --from "$BASELINE" --details
```

Both commands accept `--workspace PATH`. A comparison reuses the baseline's
worktrees and cache providers, so you can compare from a subdirectory of
the same Git checkout. A missing baseline or a different checkout requires
a fresh baseline.

Workspace and worktree measurements cover files and directories on each
root's volume. The report separates recognized project artifacts, such as
nested `node_modules`, from the directory around them. Git metadata,
unselected linked worktrees, nested Git checkouts that are discovered, and
DevDoctor's own data directory are excluded. Symlink targets stay outside
the walk.

Shared caches have their own section. The default providers are npm, pip,
pnpm, and uv. Repeat `--shared-provider ID` on the baseline to choose different
cache providers. The comparison reports overlap, changes in worktree or
cache locations, and missing measurements. Numbers describe measured disk
allocation during the interval. Other processes can contribute.

Local task baselines keep sizes, scope, and timestamps under
`task-snapshots` in DevDoctor's configured data directory. DevDoctor keeps
the newest 50. Comparisons read the baseline and leave it available for
another comparison. Use `--json` for a compact report without paths and
`--details` in your terminal for the full list and local paths.

## `devdoctor providers` — what is available here

Lists registered providers and whether each is available on this machine
and reports missing binaries and unsupported platforms. See the
[provider catalogue](providers.md) for each provider's paths and cleanup actions.

## `devdoctor review` — open recommendations in the local UI

```sh
devdoctor review --port 8731 --provider pip-cache --provider pnpm-store --open
```

Use the port printed by the running local UI. The command prints an
expiring link containing only an opaque reference. Repeat `--provider` for
up to six provider IDs. `--open` opens the link in the default browser. The
usual prompts and final confirmation inside DevDoctor control execution.

Use `--review-id` with the matching `--provider` for an exact recommendation
on v0.11.0 or later. Pass the value from `devdoctor diagnose --json`. Repeat
for multiple findings. If any finding changed, run diagnosis again.
See [Docs for agents](agents.md#open-recommendations-in-devdoctor).

## `devdoctor serve` — local web UI

```bash
devdoctor serve                       # needs the `web` extra; opens a browser tab
devdoctor serve --port 8731 --no-browser
```

`--port N` binds a specific port (`0` = random free port, the default);
`--no-browser` skips auto-opening. See the [Web UI guide](web-ui.md).
