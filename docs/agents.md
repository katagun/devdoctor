# Docs for agents

## Diagnose low disk space in your agent

Install DevDoctor from [GitHub Releases](https://github.com/katagun/devdoctor/releases)
and make sure `devdoctor` and `python3` are on PATH in the agent's local shell.
Copy the entire [`devdoctor` skill folder](https://github.com/katagun/devdoctor/tree/main/.agents/skills/devdoctor),
including `scripts/`, into the skills directory for your client. In this
repository the skill is already present in the project locations. Pi only
loads those project skills after a [project trust decision](https://docs.pi.dev/latest/security#understand-project-trust).

| Client | User skill directory | Example request |
| --- | --- | --- |
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/devdoctor/` | `/devdoctor Why did this build run out of disk space?` |
| [Codex](https://learn.chatgpt.com/docs/build-skills) | `~/.agents/skills/devdoctor/` | `$devdoctor Why did this build run out of disk space?` |
| [OpenCode](https://opencode.ai/docs/skills/) | `~/.config/opencode/skills/devdoctor/` | `Use the devdoctor skill to diagnose this no-space-left build error.` |
| [Pi](https://docs.pi.dev/latest/skills) | `~/.agents/skills/devdoctor/` | `/skill:devdoctor Why did this build run out of disk space?` |

Use a local session on the affected machine. The skill reports free space on
the volume where the command runs and summarizes what DevDoctor's configured
providers found. It distinguishes allocated size, known reclaim estimates,
**Unknown** estimates, and advice. Locations on another or unidentified
volume are labeled separately. A partial result includes counts of diagnostic
messages and skipped paths when the scan reports them.

The reporter exposes a fixed set of fields to the agent. It omits paths,
labels, recipes, diagnostic text, and custom catalogue provider names. Its
scan reads local metadata. The agent client may send the returned summary to
its model. For full details, open the Disk page or run `devdoctor scan` in
your local terminal.

If Claude Code reports `Unknown command: /devdoctor`, check that the whole
skill directory is installed and start a normal session. In the client pilot,
Claude Code 2.1.133 did not load this user skill with `--bare`.

## Direct diagnosis and optional MCP prototype

Run `devdoctor diagnose --json` from the affected workspace for the same
compact report without locating a skill script. See the
[CLI reference](cli-reference.md#devdoctor-diagnose--compact-disk-report).
The command is included in v0.10.0 and later. For older releases, use the
bundled skill script.

To try the experimental local stdio server, install the optional `mcp`
extra. This example includes the web UI as well.

```sh
uv tool install 'devdoctor[web,mcp] @ https://github.com/katagun/devdoctor/releases/download/v0.10.0/devdoctor-0.10.0-py3-none-any.whl'
command -v devdoctor-mcp
```

Register the absolute path printed by `command -v` in your client. For
clients that accept `mcpServers`, replace the example path below.

```json
{
  "mcpServers": {
    "devdoctor": {
      "command": "/absolute/path/to/devdoctor-mcp"
    }
  }
}
```

Set the server's working directory to the affected workspace using your
client's launch settings. The server reads local configuration and can
scan configured caches outside that workspace. The client can send the
returned summaries to its model. Use a trusted environment and PATH.

| Tool | Input and result |
| --- | --- |
| `diagnose_disk` | No arguments. Returns the compact CLI report. |
| `list_findings` | Pass `kind` as `review`, `advice-only` or `restricted`. Runs a fresh scan and returns up to 20 findings. |
| `get_provider_details` | Pass a shipped `provider` ID. Returns catalogue metadata. Disabled with a custom YAML catalogue. |
| `compare_disk_usage` | Pass an existing `baseline` ID from the same workspace. Returns aggregate changes and unknown counts. |
| `get_capabilities` | No arguments. Lists server tools, version and read-only status. |

All five tools use stdio. The server accepts no arbitrary path or shell
command. Capture baselines separately using the CLI. Review and cleanup
remain outside the server.

## Open recommendations in DevDoctor

When asked to review your suggestions, use the port shown by the running
local UI and pass the suggested DevDoctor provider IDs. Repeat `--provider`
for up to six providers.

```sh
devdoctor review --port 8731 --provider pip-cache --provider pnpm-store
```

Give the user the printed link, or add `--open` to open it on request.
For an exact recommendation, include the provider and the opaque
`review_id` from the same diagnosis. With both CLI and server from v0.11.0
or later, repeat `--review-id` for up to twelve findings. The HTTP equivalent
is `review_ids` in `POST /api/clean/reviews`. A fresh scan must match every
requested finding. On HTTP 409, diagnose again and ask the user to review
the new findings. The IDs grant no approval.

With provider IDs alone, DevDoctor previews up to two of the largest
findings per provider. The link holds an opaque token and lasts up to
15 minutes while that DevDoctor instance is running. If it expires or the
findings change, create a fresh one. Start a stopped UI with
`devdoctor serve --port 8731` and use the new instance's port.

The review command needs access to the running UI on `127.0.0.1`. A sandbox
can allow the scan while blocking this connection. If the UI is already running,
give the user the review command to run in their terminal. Keep their network
restrictions in place.

The user chooses what to include, answers the usual prompts, and confirms
in DevDoctor. Advice and dangerous entries in an agent review are guidance
only. After cleanup, the summary shows outcomes, measured free-space
change, and remaining footprints when available. To share a result, copy
just the outcome counts and free-space change from the local summary. The
review link is for opening the preview on the same machine.

## Compare disk usage before and after a task

Capture an explicit baseline when the user wants to measure a task. From
the affected workspace, run `devdoctor task-disk baseline` and keep its
printed ID. Add `--worktree PATH` for each linked checkout involved in the
task. Then run `devdoctor task-disk compare --from BASELINE --json` from
the same workspace. Use the same `--workspace PATH` on both commands if
your shell is elsewhere.

Report workspace changes, selected worktree changes, and shared cache
changes separately. Report missing measurements as **Unknown** and mention
scope changes. These are changes during the interval. Other processes
and worktrees can contribute. The user can run the comparison with
`--details` locally to see the paths. See the [CLI reference](cli-reference.md#devdoctor-task-disk--measure-disk-change-during-a-task).

## CLI contract for agents

The rest of this page describes direct CLI use. The portable skill offers
read-only diagnosis, task disk comparison, and local cleanup review.

## Drive DevDoctor from an agent

Run `devdoctor capabilities --json` to discover commands, arguments and flags.
Each command accepts `--json` after the command name. Keep raw reports local.
Paths, process names, command arguments and diagnostic text can identify projects.

```bash
devdoctor providers --json
devdoctor scan --json
devdoctor clean --entry-id "$ID" --json
```

Copy `ID` verbatim from `entries[].id`. Pass values as separate arguments.
Show the human the proposed actions, estimates, skipped entries and diagnostics.
For one approved entry listed in `requires_approval`, use the returned `plan_id`
as `PLAN`. The following command performs the approved cleanup.

```bash
devdoctor clean --entry-id "$ID" --plan-id "$PLAN" --approve "$ID" --execute --yes --json
```

Repeat `--entry-id` for each selected entry and `--approve` for each required
approval. If the user approves fewer entries, preview the narrower selection.
Use the same risk flags for both calls. DevDoctor checks the new proposal
against the preview. A plan ID tracks proposed actions and metadata.
It grants no permission and cannot detect every file content change.

## Drive cleanup over HTTP

Start `devdoctor serve --no-browser --json` with the web extra. Read the URL
from stdout, wait for `GET /api/health` and fetch `GET /openapi.json` for the
installed schemas. Keep the service on loopback. It has no authentication.

Send `POST /api/clean/plan` with `{"entry_ids":["ID"]}`. After review, send
`POST /api/clean/jobs` with the same selection and flags plus `plan_id` and
`"transport":"poll"`. Poll `GET /api/clean/jobs/{job_id}` with a short delay.
An active job has `pending` set to null while working.

For a `prompt` event, post the current `entry_id` and `choice` (`y` or `n`)
to the job's `/answer` endpoint. For `awaiting_confirm`, review the final
plan and post `{"confirmed":true}` to `/confirm` only after approval.
Use `/cancel` to stop. An unanswered polling decision expires after 15 minutes.

On HTTP 409, check the current job or repeat the preview. When `state` is
`finished`, inspect `audit` for outcomes and measured space changes. If
`audit.persisted` is false, the history write failed. The JSON CLI reports
the same flag as `persisted` on its cleanup result. Save the returned result
and avoid repeating the operation.

The server keeps the last 16 job outcomes in memory. After eviction or
restart, only jobs recorded in the current store remain available. HTTP 503
means the outcome could not be read. HTTP 404 means no record was found.
Neither proves that cleanup did nothing. After a timeout or missing result,
check history and rescan before considering another operation.

## Overlapping and interrupted cleanups

Use the server that started a job for decisions. A second server can report
HTTP 409 while another process holds the cleanup lock. CLI execution exits
with a structured error in JSON mode. Previews remain available.

After a crash, check `devdoctor history --json` or poll the job ID. An
`interrupted` audit may contain the approved plan and only some results.
Treat missing results as unknown. A command may have finished before its
result was recorded. DevDoctor never replays the plan. If an execution
request discovers an interrupted job, it stops after recording that job.
Rescan, preview and obtain fresh approval before another execution.

Concurrent HTTP scans can share discovery. A request with `snapshot=true`
can save one automatic snapshot even when another caller requested none.
Each caller's minimum interval applies separately. A scan overlapping
cleanup can still return live findings, but cannot save them. Request
another snapshot after cleanup if a manual snapshot returns HTTP 409.

## Capabilities

- `devdoctor scan --json` — **read-only**. Never deletes, moves, or modifies
  anything. Safe to run on any schedule, unsupervised.
- `devdoctor providers` — registered providers and availability. Check this
  before assuming a provider exists on the machine.
- `devdoctor recipe` — emits a fully commented-out cleanup script. The safe
  way to propose a cleanup for a human to review.
- `devdoctor clean` (no flags) — preview only. Discovery probes may run. No cleanup actions run. Safe to run to show the human what *would* happen.
- `devdoctor clean --execute` — **destructive**. Requires a human decision
  (see rules below). Never run unsupervised.
- `devdoctor serve` — local web UI on loopback. Do not expose it; do not
  firewall-punch it; it has no auth because it never leaves the machine.

## Rules for `clean --execute`

1. **Confirm intent first.** Only run `--execute` when the user explicitly
   asked to reclaim space / delete caches. A scan report is not consent.
2. **Preview or recipe first.** Show `clean` (preview) or the `recipe`
   script before executing, unless the user already approved a plan.
3. **Stay at or below the approved tier.** `--risk safe` with `--yes-safe`
   for routine runs. Reclaimable entries need per-entry approval —
   surface them one by one, do not pre-answer. `--allow-dangerous` only
   with explicit user say-so, never by default, never bundled into a
   routine command.
4. **Scope when you can.** `--provider <name>` narrows a run to what was
   discussed (e.g. `--provider docker`).
5. **No terminal means `--yes` or nothing.** `--execute` refuses without
   `--yes` when stdin is not a terminal. Do not add `--yes` to dodge a
   missing human — unattended `--execute` needs prior explicit approval.
6. **Report the summary.** Estimated reclaimed vs. planned, measured
   free-space change, and any APFS-snapshot caveat. If free space lags,
   check `time-machine-local-snapshots` (macOS) before declaring success.

## Reading `scan --json`

- Headline: `total_reclaimable_bytes`. Breakdown: `per_provider` (biggest
  first). Detail: `entries[]` with `provider`, `label`, `path`,
  `size_bytes`, `risk`, `actions`.
- Sizes are estimates: `footprint_bytes` (allocated),
  `reclaimable_bytes` (expected freeing), `shared_bytes` (hard-linked,
  counted once). Do not present estimates as measured freed bytes.
- `diagnostics` can identify discovery failures and unreadable paths.
  Summarize the limitations and keep the raw diagnostic text local.
- The Rich table truncates when captured: always parse `--json`, never the
  human table.
- `path` may be `null` (non-path entries like snapshots). `risk` is one of
  `safe` / `reclaimable` / `dangerous`.

## Safety model in one paragraph

Preview by default. Risk tiers gate execution (safe auto-approvable,
reclaimable requires approval, dangerous
skipped unless `--allow-dangerous`); cleanup actions are typed deletions or
argv commands, never shell strings; every run is recorded in the shared
history log. Full version: [Safety model](safety-model.md).
