# Workstation measurements and agent scenarios

On 2027-01-01, four clients completed all 36 scripted checks. Two small local
models gave fully correct answers on 3 of 18 schema-constrained attempts and
0 of 18 plain JSON attempts. Keep exact review validation on the server.
A client can deliver the right report even when a model misinterprets it.

## Resource baselines

[Raw samples](workstation-benchmarks.jsonl) from commit cb6636f include
[Linux x86_64, Python 3.12.16](https://github.com/katagun/devdoctor/actions/runs/53171153131)
and [macOS arm64, Python 3.12.10](https://github.com/katagun/devdoctor/actions/runs/53171153025).
Each row below summarizes three fresh interpreter processes on one runner.
Latency is the median. Both memory columns show the largest observed peak.

| Case | Runner | Time (ms) | Python allocations (bytes) | Process RSS (MiB) |
| --- | --- | ---: | ---: | ---: |
| Tree | Linux | 271.76 | 76,386 | 30.11 |
| Tree | macOS | 361.21 | 97,004 | 32.66 |
| Output | Linux | 74.20 | 876,978 | 31.13 |
| Output | macOS | 84.03 | 880,549 | 36.66 |
| JSONL | Linux | 155.49 | 9,555 | 30.14 |
| JSONL | macOS | 174.79 | 9,838 | 32.48 |
| SQLite | Linux | 137.43 | 4,944 | 35.29 |
| SQLite | macOS | 152.92 | 4,944 | 36.98 |
| Slow consumer | Linux | 155.53 | 1,067,855 | 31.03 |
| Slow consumer | macOS | 252.95 | 1,067,844 | 33.55 |

- **Tree** sizes 10,000 files of 1 KiB across ten roots.
- **Output** runs a fixed Python child through the cleanup command runner.
  It writes 32 MiB to each pipe. The two retained tails total 262,198 characters.
- **JSONL and SQLite** look up the oldest of 20,000 cleanup records, each
  with a 512-character detail field.
- **Slow consumer** sends 2,048 chunks of 16,384 characters to the web progress
  queue. The reader sleeps 2 ms between events. The queue peaked at 62 events
  during output and still delivered the final event.

Timing and Python allocation tracing exclude fixture setup. Peak RSS covers
the entire parent process, including setup, and excludes child processes.
These samples include tracing overhead and runner variability. Use them to
investigate regressions on comparable hardware, without hard timing thresholds.

Run from the repository root. Use `--case tree`, `output`, `jsonl`, `sqlite`
or `slow` to take one sample. The Linux CI and macOS desktop jobs also print
the full set as JSON lines.

```sh
uv sync --frozen --extra dev --extra web
uv run --no-sync python scripts/bench_workstation.py
```

## Scripted client checks

The [pilot](README.md) uses temporary homes and a scripted local model endpoint.
Each installed client reads the skill and runs shell commands. The three
routes exercise the portable skill fallback, the CLI's JSON diagnosis and
a fixed bridge to the real read-only MCP server over stdio. Modern installations
normally use the CLI first. This experiment isolates the fallback and does
not measure native client discovery of MCP tools.

```sh
uv run --no-sync python -m tests.agent_pilot.scenarios --hosts terminal
uv run --no-sync python -m tests.agent_pilot.scenarios --hosts codex claude opencode pi
```

| Client | Skill | CLI | MCP bridge |
| --- | ---: | ---: | ---: |
| Codex 0.172.0 | 3/3 | 3/3 | 3/3 |
| Claude Code 2.1.133 | 3/3 | 3/3 | 3/3 |
| OpenCode 2.4.3 | 3/3 | 3/3 | 3/3 |
| Pi 1.10.0 | 3/3 | 3/3 | 3/3 |

The fixture replaces discovery with synthetic entries. Each check validates
redaction and the report returned through the client. The driver makes the
loopback HTTP review requests. No cleanup runs and the audit history stays empty.

- **Volumes** puts a 20× larger cache on a different device. Only the device
  number comes from `/dev`. All three routes rank the 163,840-byte workspace
  pip cache first.
- **Partial** preserves a diagnostic, a skipped path and an unknown reclaim
  estimate. The footprint remains available.
- **Changed** adds seven bytes after an initial preview. The CLI and MCP
  return the same review ID. Reusing it returns HTTP 409 with
  `finding_changed`. The fallback has no review ID, so a provider-only
  request returns HTTP 201 with a fresh preview reflecting the larger size.
  A new preview cannot confirm the old recommendation.

## Local model interpretation

[Scores](scenario-results.jsonl) cover one response per model, route, case
and output format. The models received sanitized reports and the observed
review outcome for the changed case. Free space was fixed at 4,096 bytes and
review IDs were masked. Models had no tool access. These are independent
inference trials, separate from the scripted client runs.

| Model | JSON | JSON schema | Fully correct schema answers |
| --- | ---: | ---: | --- |
| Qwen2.5 7B (`845dbda0ea48`) | 0/9 | 2/9 | Partial via CLI and MCP |
| Qwen2.5-Coder 1.5B (`d7372fd82851`) | 0/9 | 1/9 | Partial via fallback |

An exact answer gives only the provider (`pip-cache`), original status
(`ok` or `partial`), reclaim estimate (163,840 or null for partial), and
next step (`rediagnose` after a change, otherwise `review`). With a schema,
all six multi-volume answers chose the right provider but misstated status.
No changed-case answer got all four fields right. The normalized CLI and MCP
inputs were identical. This sample cannot establish a model advantage for
either interface or predict hosted model performance.

With both models installed in Ollama, start a local server in a separate terminal.

```sh
OLLAMA_HOST=127.0.0.1:11435 OLLAMA_NO_CLOUD=1 OLLAMA_NUM_PARALLEL=1 OLLAMA_CONTEXT_LENGTH=8192 ollama serve
```

The scorer uses temperature zero, seed 42 and a 180-token generation limit.
It records field errors and elapsed time, omitting raw model responses.

```sh
for mode in json schema; do
  uv run --no-sync python -m tests.agent_pilot.scenario_models \
    --models qwen2.5:7b qwen2.5-coder:1.5b --format "$mode"
done
```
