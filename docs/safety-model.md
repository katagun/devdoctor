# Safety model

DevDoctor runs destructive commands, so safety is the design — not a flag.

## The five guarantees

1. **Preview by default.** `clean` without `--execute` prints the report and
   stops. Discovery probes may run. No cleanup action runs.
2. **Review before execution.** Interactive cleanup shows the plan before
   final confirmation. For agents, preview with `clean --json` and pass
   the returned `--plan-id` when confirming the plan with `--yes`.
3. **Risk tiers gate execution.** `safe` entries may be auto-approved with
   `--yes-safe`. `reclaimable` entries require approval through the interactive prompt or a specific entry approval tied to a preview.
   `dangerous` entries are **skipped** unless `--allow-dangerous` is passed
   explicitly — and are usually advice-only (an `echo` describing what you
   could do, not an `rm`).
4. **No shell.** Cleanup actions are typed path deletions, argv command
   lists, or non-executable advice. Commands never pass through a shell;
   paths are quoted.
5. **Cleanup history.** The CLI and web UI share a history log
   (`devdoctor history`). If a write fails, the cleanup result still matters.
   A false `persisted` flag on a CLI result, job audit or web completion
   event means the history write failed. Check current state before retrying.

## Coordination and crash recovery

On macOS and Linux the CLI and local servers share one disk cleanup lock
under the same XDG data home. Keep that location consistent across clients.
The lock covers selection, confirmation, execution and recording the result.
Cleanup commands inherit it so a command that survives its parent can
continue to exclude a second cleanup. The lock is advisory and only
coordinates participating processes on the same machine.

Before running commands, DevDoctor writes a private checkpoint in the
configured data directory. It contains the job ID, approved actions and
local paths. Keep that directory private. If the checkpoint cannot be
written, cleanup stops. After a process exits unexpectedly, checking
history, job status or the dashboard reconciles the checkpoint with the
audit store. An existing terminal audit wins. Otherwise DevDoctor records
an interrupted run with any complete results it can read and clears the
cached dashboard. It never retries a command on recovery.

Keep the same storage configuration when checking an interrupted job.
Recovery covers process crashes. It cannot guarantee that an external
command finished, or that a power loss preserved the most recent write.

## Numbers are honest about being estimates

Disk figures distinguish **footprint** (allocated storage), **estimated
reclaimable** space, and **shared** hard-linked allocations. Cleanup results
stay estimates unless a provider explicitly verifies the post-clean size.
The end-of-run summary compares estimated reclaimed vs. planned alongside
the measured free-space change — and on macOS it says so when APFS local
snapshots hold the measured change down. See the
[FAQ](faq.md#why-did-my-free-space-not-change-after-a-cleanup).

## Edge cases the model already handles

- Unused Docker volumes are reviewed and removed **individually**. Anonymous
  volumes are reclaimable; named volumes are dangerous and stay off by
  default because they may contain durable application data.
- Before deleting a directory recursively, DevDoctor checks the target and
  its descendants for Git directories, worktree pointers and bare repositories.
  A match or an unreadable directory makes the whole entry advice only.
  After confirmation, DevDoctor checks every target again before running the
  first action for that entry. Tool-managed commands have their own rules.
- A nested repository or ignored data such as `.env` files and local databases
  blocks worktree removal. Only whole ignored directories named `node_modules`,
  `__pycache__`, `.pytest_cache`, `.mypy_cache` or `.ruff_cache` are exempt
  from the ignored data check. DevDoctor repeats both checks before removal.
- If `uv cache dir` cannot identify the active cache, DevDoctor shows the
  fallback location as advice only.
- Covering entries (e.g. the Time Machine all-but-newest bundle) are
  prompted before what they cover; approving the bundle resolves the rest as
  skipped, declining prompts each one individually.
- `recipe` always emits a **fully commented-out** script. Nothing runs until
  you uncomment it.
- Without a terminal, `--execute` refuses to run unless `--yes` is passed —
  unattended runs cannot happen by accident.

## For agents and automation

Scan is read-only and safe to run on any schedule. `clean` needs `--execute`
plus an explicit human decision for anything above `safe`; never pass
`--allow-dangerous` without explicit user say-so. The full agent procedure
lives in [Docs for agents](agents.md).
