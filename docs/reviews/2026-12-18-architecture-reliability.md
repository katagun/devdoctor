# Architecture and reliability review

Reviewed main at `07f45b1` on 2026-12-18. This review follows the operations
that can change local state, the results an agent relies on, and the supporting
storage. It covers the Python CLI and services, HTTP polling and event streams,
and the read-only MCP interface. The desktop shell and individual provider
implementations were outside the detailed review.

## Architecture

- The CLI and web service share selection, cleanup planning and the
  `iter_cleanup_events` state machine. Keep approvals, risk tiers and final
  target checks there. The adapters need different cancellation and progress
  handling, but both owe a result once an action starts.
- A static check of explicit imports across 90 Python modules found no cycle.
  The standalone web app assembles CLI metadata at startup. The web factory
  accepts metadata from its caller. Keep command discovery out of route handlers.
- The CLI and MCP server share the bounded diagnostic projection. The MCP
  dispatcher has an explicit read-only tool list and no cleanup path. The
  portable skill has a separate fallback projection, covered by parity tests.
- The HTTP and CLI memory adapters both use the memory service. Validation
  belongs in the action dispatcher so the same action has the same meaning
  through either interface.

## Findings addressed in this change

| Priority | Observed failure | Change and regression check |
| --- | --- | --- |
| High | A confirmed inspection with the ID and target of a service stop reached the stop command. | Require the service action kind too. Assert zero shell calls for mismatched Docker and local model actions in both adapters. |
| High | After a successful or failed cleanup, a full audit store made a poll return 404. | Retain recent terminal results in the server. Return the outcome and `persisted: false` on write failure. Verify a single command and repeated reads with filesystem and SQLite errors. |
| High | Immediate cancellation could bypass job teardown. A second cancellation could interrupt it. | Let the runner unwind once, protect the audit after execution, and test cancellation before startup and while a slow write finishes. |
| High | Command timeouts or OS errors during memory operations escaped without an action result. | Report uncertainty and record the error. Never run the command again automatically. |
| High | CLI dashboard invalidation depended on a successful audit append. | Attempt invalidation independently after an attempted or interrupted operation. Verify both stores. |
| Medium | Optional SQLite writes or history lookups could discard completed scans. | Keep the disk or memory report when the optional storage operation fails. Explicit snapshot saves still require storage. |
| Medium | Web commands with long lines could lose results at the stream reader's line limit. | Read chunks and decode UTF-8 incrementally. Test a long unbroken stream including multibyte characters. |
| Medium | Filtering a dashboard recomputed unknown estimates from just the largest 64 rows. | Store per-provider counts before truncation. Old caches lack those counts until the next full scan. |

The server keeps 16 terminal payloads per process. A restart or eviction
removes the fallback. A missing record cannot establish that an operation
did nothing. The failure tests use temporary homes, isolated data and fake
commands. They simulate storage errors without filling a physical disk.

## Next review priorities

1. **Recovery across processes.** The single active job slot and dashboard
   generation belong to one server. A separate CLI process or server does
   not share them. Test concurrent writers, overlapping cleanups and a process
   killed between execution and audit. Define recovery behavior before adding
   automatic retries. A plan fingerprint checks the proposal, not completion.
2. **Snapshot consistency.** The scan coalescer keys the outer scan by filters
   and generation. Concurrent requests with different snapshot preferences
   can inherit the first request's write policy. Test both arrival orders and
   separate discovery sharing from snapshot policy.
3. **Resource limits.** Streaming now handles long lines, but command output
   is still accumulated. Measure sustained output and slow subscribers before
   choosing buffer limits. Historical job lookup also reads the entire audit
   history when the in-memory result is absent.
4. **Agent evidence.** Keep the skill as the default. The hosted comparison
   used one client and one fixture. Compare partial reports, unknown estimates
   and multiple volumes across clients before expanding MCP.

## Reproduction

Run the reliability tests and the coverage gate from a development checkout.

```sh
uv run --extra dev --extra web pytest -q tests/test_reliability.py
uv run --extra dev --extra web pytest --cov=devdoctor \
  --cov=.agents/skills/devdoctor/scripts --cov-branch --cov-fail-under=100
```
