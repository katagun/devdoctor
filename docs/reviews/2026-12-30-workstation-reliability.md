# Workstation reliability review for v0.11.0

Reviewed v0.10.0 at `3391e98` on 2026-12-30. The [milestone](https://github.com/katagun/devdoctor/milestone/4)
tracks seven release blockers (P0) and two follow-ups (P1). The review
followed a finding from discovery to human approval, execution, and history.
Tests used disposable homes, synthetic providers and temporary stores.

## Findings and changes

### Provider safety

[Issue #261](https://github.com/katagun/devdoctor/issues/261)
covers typed path deletions. The review sampled path providers, grouped
session cleanup and the separate Git worktree verifier. A recursive target
could pass the nested-repository check after being replaced by a different
ordinary directory. Individual file deletions did not run that check.

Capture device and inode with `lstat` when constructing the action. Include
them in approval comparisons. Check all members before a group starts and
each target again before dispatch. A test redirects a parent symlink while
leaving a valid file at the same relative name. Another replaces a target
between two actions. Worktree integration checks and risk gates still apply.

This check detects replacement at the time of inspection. It cannot make
a subsequent external command atomic, detect all in-place edits, or inspect
everything a third-party tool manages. No production cleanup was performed.

### Disk accounting

[Issue #260](https://github.com/katagun/devdoctor/issues/260) reproduced
21 GiB classified against 8 GiB used on a simulated filesystem. Only 2 GiB
belonged to it. The capped percentage hid the discrepancy. The same mix
could trigger a snapshot warning even when a different disk changed.

Keep each question scoped. The disk usage endpoint reports the root
filesystem, diagnosis reports the workspace, and coverage includes only
entries with known paths on the home filesystem. Cleanup samples the
approved targets' filesystem using a surviving ancestor. Mixed, unavailable
or changed devices cannot yield a comparable delta. Estimates and individual
outcomes remain available. Other writers and shared APFS space can still
affect free bytes. Device IDs identify filesystems, not physical drives.

### Resource limits and failures

- [Issue #262](https://github.com/katagun/devdoctor/issues/262) covers
  cleanup commands and event delivery. Both CLI and web drain stdout and
  stderr and retain the last 131,072 characters per stream plus a truncation
  marker. Persisted command error detail keeps the last 4,096 characters.
  The 64-event queue reserves room for decisions and completion. A slow
  client can miss progress. The final payload carries results. A second
  stream receives HTTP 409. These limits do not cap plan size or all
  discovery command output.
- [Issue #263](https://github.com/katagun/devdoctor/issues/263) covers
  polling and interrupted-job reconciliation. Both previously materialized
  every audit record. SQLite now reads cleanup records through a cursor.
  JSONL retains the latest match in the newest matching rotation. Memory
  is bounded by record size. Worst-case lookup time remains linear.
- [Issue #265](https://github.com/katagun/devdoctor/issues/265) reproduces
  the memory endpoint failure seen during the v0.10.0 install check. Missing
  or stalled utilities now fail independently with a five-second timeout
  per probe. Live reports and saved snapshots include `unavailable_probes`.
  The UI flags partial data. Missing VM statistics leave pressure unknown.

A macOS Python 3.12 smoke test ran a Python child through `cleanup.run_step`
with repeated 64 KiB writes to each pipe. At 1 MiB and 32 MiB per stream,
the parent retained 262,198 characters in both cases. Peak allocations
reported by `tracemalloc` were 813,875 and 876,449 bytes respectively.
This measures Python allocations in one run, excluding child and native
memory. It is not a cross-platform benchmark.

### CLI, API, skill and MCP

[Issue #259](https://github.com/katagun/devdoctor/issues/259) reproduced
a review that omitted the only actionable cache because two larger rows
were advice. Diagnosis ranks by kind and workspace while a provider-only
review selects the largest two rows. A similar mismatch occurs across disks.

The shared diagnostic projection now supplies an opaque `review_id` for
named reviewable findings. The CLI passes requested IDs to the local API,
which rescans and checks the full selection. A missing or changed finding
requires fresh diagnosis. Older provider-only clients retain their broad
preview. Exact requests reject a server that does not acknowledge the IDs.
The reference grants no permission. The user still selects and confirms,
and MCP remains read-only.

The real CLI and loopback API opened a review for the exact synthetic pip
cache without changing its contents. The portable fallback for older
installs still provides provider-level recommendations only.

### Desktop lifecycle

[Issue #264](https://github.com/katagun/devdoctor/issues/264) covers an
exit race. Electron previously treated successful signal delivery as process
exit. Quit now waits for exit, escalates after two seconds and limits the
second wait. A Node child configured to ignore SIGTERM exited via SIGKILL
in a local smoke test with a shortened grace period. Unit tests cover clean
exit, missing children, escalation and a missing exit event.

## Follow-up results on 2027-01-01

- [#266](https://github.com/katagun/devdoctor/issues/266) shipped a single
  bound server socket, a versioned health check and a user-controlled restart.
  The packaged app recovered from an idle backend exit in a disposable home.
- [#267](https://github.com/katagun/devdoctor/issues/267) added
  [two-platform benchmarks and scenario results](../../tests/agent_pilot/WORKSTATION.md).
  The client tests used scripted calls. The model trials used two local models
  and synthetic sizes, so hosted inference and real multi-disk loads remain
  unmeasured.
- Release review found that missing Linux memory availability could look like
  critical pressure. Malformed macOS statistics could also interrupt a report.
  Regression tests now cover both and verify that planning stops when a
  current reading is unavailable.

## Regression checks

Run the focused Python tests and the existing coverage gate from the repository.

```sh
uv run --extra dev --extra web pytest -q tests/test_workflow_reliability.py
uv run --extra dev --extra web pytest --cov=devdoctor --cov=.agents/skills/devdoctor/scripts --cov-branch --cov-fail-under=100
(cd web && bun ci && bun run test && bun run test:e2e)
```
