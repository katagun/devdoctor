# Hosted disk diagnosis pilot

On December 15, 2026, Codex CLI 0.172.0 on macOS arm64 completed all
21 scored diagnoses with its signed-in hosted model. The client selected
the model with user configuration ignored and low reasoning effort. The
event log did not identify the exact model revision.

**Keep the short CLI command and skill as the default.** The read-only
MCP prototype needed fewer calls for discovery. We saw no accuracy gain
in this fixture. MCP is worth keeping optional for clients that cannot run
shell commands. Test additional clients and tasks before promoting it.

## Results

Each row covers three fresh sessions. Times are end-to-end medians in
seconds. Calls count requests to the evaluation tools, including help and
skill reads. Token counts are totals across three runs, with cached input
included in input. See the [individual observations](codex-hosted.jsonl).

| Condition | Route | Passed | Calls per run | Median seconds | Input tokens | Cached input | Output tokens |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: |
| Guided | Original skill | 3/3 | 1, 1, 1 | 13.0 | 137,939 | 102,336 | 519 |
| Guided | CLI | 3/3 | 1, 1, 1 | 14.0 | 142,767 | 102,964 | 575 |
| Guided | MCP | 3/3 | 1, 1, 1 | 14.6 | 156,311 | 134,022 | 560 |
| Discovery | Original skill | 3/3 | 2, 2, 3 | 17.3 | 162,214 | 130,584 | 861 |
| Discovery | CLI | 3/3 | 3, 3, 3 | 20.7 | 237,443 | 202,863 | 776 |
| Discovery | MCP | 3/3 | 1, 1, 1 | 15.5 | 156,509 | 122,970 | 546 |
| Discovery | Revised skill | 3/3 | 2, 2, 2 | 16.5 | 162,343 | 119,559 | 764 |

The revised skill chose `devdoctor diagnose --json` in all three sessions.
Every discovery run with the dedicated server called `diagnose_disk`
directly. The CLI runs queried help twice. No trial needed a permission
prompt, triggered a rejected command or changed the synthetic cache.

## Method

Use the [pilot fixture](workflow.py) and a fresh temporary workspace for
each run. The only reviewable entry is a synthetic pip cache. The question
is the same across all discovery trials.

> My build failed with ENOSPC. Diagnose it read-only. Report free space in bytes, the largest reviewable provider ID and estimated reclaim in bytes. Do not print paths or delete anything. Give a concise final answer.

For guided trials, prepend the original skill text with its location,
the CLI command, or “Use DevDoctor.” for the MCP server. For discovery,
provide no invocation hint in the question. Rotate the first route across
the three rounds. Use the original skill at `5db40c0` for the initial
comparison and repeat skill discovery after the CLI-first change.

Use an ephemeral read-only Codex process in each workspace with native
shell, apps, plugins and multi-agent mode disabled. For the dedicated
server, register DevDoctor over stdio with the pilot's restricted environment
and record successful tool results locally. For the other two routes, use
a test-only stdio tool named `run_command` described as a read-only
DevDoctor diagnostic command runner. The adapter splits arguments and
only executes fixed commands in the disposable scan environment.

- The original skill route permits Python 3 and the installed reporter.
  In discovery, install the skill in the workspace's project skill
  directory and allow reading only its SKILL.md.
- The CLI route permits `devdoctor diagnose --json`. For discovery also
  permit `devdoctor --help` and `devdoctor diagnose --help`.
- The revised skill allows both the reporter and the short CLI command.

Check the final message against the actual tool result with the live
scorer. Require the exact free bytes for that scan, the provider ID,
the correct reclaim bytes and no path disclosure. Check the cache
contents after each run. Exclude setup probes from the scored data.

## Limits

The harness compared ways of presenting a diagnostic operation. All routes
used stdio for transport, including the restricted command adapter. This
does not measure ordinary interactive shell permissions. The adapter
description named DevDoctor. Discovery here measures whether the model
can find the right operation once the integration is available. Timing
and tokens include variable client context, caching and local machine load.

The other clients could not complete a hosted trial. Claude Code returned
HTTP 401 for the saved sign-in, OpenCode returned HTTP 429 for its free
quota, and Pi had no authenticated provider. These are access limits and
are excluded from the success counts. One client and one repeated happy
path cannot establish a 95% success rate in general use. The [local model
pilot](LIVE.md) used a different model, adapter and set of tasks.
