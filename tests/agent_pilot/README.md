# DevDoctor agent integration pilot

See [workstation scenarios and measurements](WORKSTATION.md) for multi-volume
diagnosis, partial scans, changed reviews and the two-platform resource baselines.

The terminal test and four real client binaries drive the same installed
DevDoctor CLI, portable skill and local HTTP service. A scripted loopback
endpoint supplies the tool calls. This checks what each client loads, runs and
returns to a model. It does not measure how often a live model chooses the
right tool or correctly interprets a report.

## Run the pilot

From a checkout with Python 3.12 and uv, run the terminal reference first.
The normal pytest suite and Linux CI include this test.

```sh
uv sync --frozen --extra dev --extra web
uv run --no-sync pytest -q tests/agent_pilot/test_workflow.py
```

Install the desired clients on PATH. No model subscription or API key is
needed. Run the client suite explicitly. Missing client binaries fail the
selected tests. Use `-k codex`, `-k claude`, `-k opencode` or `-k pi` to select
one client.

```sh
uv run --no-sync pytest -v tests/agent_pilot/clients.py --durations=8
```

Run only from a trusted checkout. The tests create temporary client homes and
install a copy of the repository skill in each client's user skill directory.
Client processes receive an explicit environment with a local model URL and no
inherited credentials. Only use trusted client installations. Clients can
perform their own background operations.

The scripted model requests four shell commands for the full workflow. The
test supplies a separate temporary home and a PATH containing only Python and
DevDoctor to those commands. The Codex workflow enables network access for
that test process to reach the local review API. This permission allows more
than loopback. No user settings are modified. The missing CLI test keeps the
default Codex network restriction.

## What each pass proves

1. The model request contains the actual skill instructions and its installed
   location. OpenCode also has to advertise and load the skill by ID.
2. The reporter finds a synthetic pip cache on the workspace volume. The
   fixture checks the reclaim estimate against the local API and rejects
   private filenames, raw paths and cleanup actions in the returned summary.
3. The review link resolves on the correct server to the expected provider
   and entry. Only the test driver reads the full review. The fixture verifies
   the original cache survives and no cleanup is recorded.
4. A baseline from a workspace with spaces in its name is reused after a
   simulated build. The result must separate measured build and shared-cache
   growth, with zero worktree growth. The fixture checks both against allocated
   filesystem blocks.
5. A second run with DevDoctor missing from the test PATH must deliver
   `unavailable` and `devdoctor_not_found` through the real client tool.

## Observations on macOS arm64

The pilot ran against DevDoctor source based on `19d1e67` with Python 3.12.16.
Both scenarios passed twice for each client.

| Client | Tested version | Skill invocation | Integration finding |
| --- | --- | --- | --- |
| Codex | 0.172.0 | `$devdoctor` | Default workspace-write networking allowed diagnosis and blocked the review request. The user can run the review command in a local terminal. |
| Claude Code | 2.1.133 | `/devdoctor` | Normal mode resolved the user skill. Adding `--bare` returned an unknown command with exit status zero. |
| OpenCode | 2.4.3 | `Use the devdoctor skill` | The standalone client requested the skill separately before using its shell tool. |
| Pi | 1.10.0 | `/skill:devdoctor` | The user skill resolved with extensions and MCP disabled. |

See the [live evaluation](LIVE.md) for real model choices, tool calls,
permission failures and timings. The four-client matrix still needs a Linux run.

The [hosted comparison](HOSTED.md) covers diagnosis through the original
skill, the short CLI command, the read-only MCP prototype and the revised
skill. It separates successful model calls from provider access failures.
