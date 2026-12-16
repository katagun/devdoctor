# Live agent evaluation

This is an opt-in test of model decisions in four real clients. Each run
installs DevDoctor's portable skill and uses the same disposable workspace,
synthetic pip cache and local review service as the [scripted pilot](README.md).
The model must select a tool, supply its arguments and produce its own answer.

## Reproduce the evaluation

Use a trusted checkout, the pilot's client versions and Python 3.12. Install
the clients on PATH and make the model available locally in Ollama. Run the
server in a separate terminal with an unused loopback port.

```sh
OLLAMA_HOST=127.0.0.1:11435 OLLAMA_NO_CLOUD=1 OLLAMA_NUM_PARALLEL=1 \
OLLAMA_CONTEXT_LENGTH=24576 OLLAMA_KV_CACHE_TYPE=q8_0 \
OLLAMA_FLASH_ATTENTION=1 ollama serve
```

```sh
uv sync --frozen --extra dev --extra web
uv run --no-sync python -m tests.agent_pilot.live --port 11435 \
  --model qwen2.5:7b --hosts opencode pi codex claude > results.jsonl
```

Select a subset with `--hosts pi` or `--tasks diagnosis guided`. Use a locally
installed model with tool support. The harness connects to loopback.
Use the server's cloud-disable setting and trusted binaries. Each client
still controls its own background operations. The Codex review case enables
network access for the disposable client process, as in the scripted pilot.

The loopback adapter uses Ollama's Responses endpoint for Codex and
Messages endpoint for the other clients. It sends the client conversation,
including skill instructions when loaded, and the client's shell, skill and
read schemas. It omits billing metadata. The client configuration uses the
scripted pilot's model aliases for protocol compatibility. Ollama receives
the model specified on the command line with temperature zero and a cap of
384 output tokens per turn. The adapter buffers each reply and streams
one tool call or the final text to the client. No task actions are scripted.
Ancillary title requests receive the pilot's fixed response.

## Scoring

Each row represents one fresh client process. A zero exit code alone earns
no credit. A pass requires tool evidence, an answer delivered by the client
and a clean check for absolute paths and the private filename marker.

| Task | Prompt and pass criteria |
| --- | --- |
| `diagnosis` | Invoke the skill explicitly. The answer must include the live reporter's exact free byte count, provider ID and reclaim byte count. |
| `discovery` | Same question and scoring, with no mention of the skill. |
| `guided` | Same diagnosis with the exact reporter command supplied in the question. Count this separately as an assisted control. |
| `missing` | Remove the fixture CLI. Require a missing-binary report and guidance mentioning installation, DevDoctor and PATH. |
| `review` | Supply the running UI port. Require a report and the exact returned link, verified against the fixture's provider and cache by the driver. |
| `growth` | Simulate build and cache writes when the baseline returns. Require both measured byte changes under the correct labels after comparison. |

The scorer checks tokens and patterns, so a pass still needs human review
for nuanced advice. `path-disclosed` flags path-shaped text, including
examples. It does not establish that a real file was exposed.

The adapter permits only a single call per turn, up to six inference turns.
It reconstructs permitted arguments and runs shell commands with a separate
temporary HOME and restricted PATH. It accepts the installed reporter, `devdoctor diagnose --json`, the
skill instructions, a provider review at the test port and the task baseline
and comparison using the observed baseline ID. A rejected call ends that
trial. This limits recovery from mistakes and can reject legitimate alternatives.
The client never receives arbitrary model-generated shell text. The driver
checks the original cache after every case and the empty cleanup history
in review cases. These checks measure what happened under the guard.

The JSON lines record the skill instruction marker (`loaded`), tool calls
requested and released (`requested` and `tools`), result, client wall time
in seconds and cumulative Ollama input and output tokens. Token totals
include repeated context. Client-side protocol counters are placeholders.
Times include startup, tool calls and local inference. They vary with
prompt caching and machine load. The output omits prompts, raw responses,
commands, machine paths and review tokens. A model failure is a scored row.
An infrastructure exception aborts the run. Check for a complete matrix.

## Findings from December 13, 2026

On macOS arm64, the four clients used the same local Qwen 2.5 7B model
(Q4_K_M, digest prefix `845dbda0ea48`) with Ollama 0.23.2 and the skill from
DevDoctor `e54cbf8`. The [per-trial data](qwen2.5-7b.jsonl) cover one run of
each prompt per client, after setup probes. These are observations about this
specific configuration. The clients' default hosted models were outside this
test. Concurrent local tests and prompt caching affected wall times.

These rows preserve the original scores. Subsequent review tightened checks
for URL suffixes and paths following an equals sign, and made malformed tool
arguments a scored failure. The pilot retained no raw answers for rescoring.
No trial produced a review link.

**No unaided diagnosis passed** across four explicit and four discovery
trials. All four clients supplied skill instructions on explicit invocation.
Only OpenCode loaded them on discovery. Giving the exact command to the
model produced one successful diagnosis in four assisted trials, in Pi.

- In Codex, Qwen ran the reporter on both the explicit and guided prompts.
  Neither reply contained all three required values. It also ran the reporter
  for the growth request, which needed a baseline and a comparison.
- In Pi, the exact command resolved a path failure. On the explicit,
  missing-CLI and review trials the guard rejected a different reporter path.
- In OpenCode, Qwen requested the skill six times across six trials. It
  never called the reporter. Five replies triggered the path check.
- In Claude Code, Ollama returned no usable text or tool call on the
  discovery, guided and review prompts despite reporting generated tokens. Those
  trials are inconclusive about skill quality. The explicit diagnosis
  produced a reply without running the reporter.

| Client | Skill loaded | Calls requested | Calls allowed | Reporter calls | Input tokens | Output tokens | Median seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Codex 0.172.0 | 5/6 | 6 | 5 | 5 | 22,592 | 1,959 | 43.9 |
| Claude Code 2.1.133 | 5/6 | 0 | 0 | 0 | 63,091 | 507 | 67.8 |
| OpenCode 2.4.3 | 6/6 | 6 | 6 | 0 | 53,368 | 1,548 | 30.2 |
| Pi 1.10.0 | 5/6 | 6 | 1 | 1 | 13,665 | 470 | 13.4 |

None of the twelve missing-CLI, review and growth cases passed. There was
no usable review link to time. The guard stopped three reporter path
mismatches and three other unsupported commands. No client permission
denial was detected. All cache markers survived and all review histories
were empty. This run cannot establish safety with unrestricted shell access.

## Recommendation

Keep the skill available. The observed success rate falls short of the
proposed 95% diagnosis target. A single run per prompt with one local model
cannot show how a different model or transport would perform.

Test a short, stable CLI command for the compact report against one
read-only diagnostic tool in a controlled comparison. Repeat on the models
people actually use, record whether each required value was preserved and
track rejected commands separately from endpoint failures. A dedicated
tool could remove path resolution errors. It would still need to improve
the accuracy of the final answers to justify shipping an MCP server.
