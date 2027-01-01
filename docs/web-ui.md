# Web UI guide

The web UI is the same engine behind a local dashboard. Nothing leaves your
machine: the server binds loopback and serves the SPA plus a JSON API.

## Launch

```bash
# Install the GitHub release wheel with the web extra
uv tool install 'devdoctor[web] @ https://github.com/katagun/devdoctor/releases/download/v0.11.0/devdoctor-0.11.0-py3-none-any.whl'

# Launch (opens a browser tab at a random free port)
devdoctor serve

# Pin the port, or skip the auto-open tab
devdoctor serve --port 8731 --no-browser
```

`--port 0` (the default) picks a random free port; `--port N` binds `N`.

## Pages

- **Disk** — the scan as charts and tables, with live progress while a scan
  runs (providers finished, bytes found so far, what is still running). Risk
  chips and "untouched for" chips (30d+, 90d+, 6mo+, 1y+; the web form of
  `scan --older-than`, entries of unknown age left out) narrow the rows already
  loaded without another scan, and the totals row states how much of the
  volume's used space an unfiltered scan accounts for.
  Choose **Coverage details** to run a read-only scan with all available
  providers and see the largest unclassified directories in your home folder.
  The report shows skipped or unreadable paths separately, with a count and
  up to ten examples.
  Choose **Duplicate files** and then **Find duplicates** to compare files
  of 50 MB or more in personal and project folders. The search reads matching-size
  files locally. Repeated bytes count copies beyond one per group. Actual savings
  depend on shared storage. No files are selected for cleanup.
- **Memory** — RAM pressure and top live consumers by RSS. **Terminate** shows
  the process name and PID. Confirming sends SIGTERM and may lose unsaved work.
  The workload planner counts each target once and keeps memory in reserve
  for the operating system. Inspecting a browser contributes no estimated savings.
  Partial reports list unavailable sources. If the system cannot measure
  available memory, the planner pauses and the API returns HTTP 503.
- **Cleanup wizard** — the plan, per-entry prompts, and live output,
  step by step: the GUI form of `clean --execute`.
- **History** — past cleanup runs, shared with the CLI's `history` log.
- **Snapshots** — capture and diff disk states, shared with the CLI's
  `snapshot` / `diff` store. With no snapshot selected, **Storage growth**
  shows up to five providers with the largest net increases in disk footprint.
  It uses the latest three to seven snapshots from the same host and platform,
  including only providers with a positive measured size in each. The count
  shows how often the size increased between scans. Open a provider to inspect
  it on Disk. Reading the trends uses saved data and starts no scan.
  **Recurring caches** lists up to five caches that shrank and refilled
  at least twice within the same window, ranked by the last qualifying rise.
  Each drop and rise must reach 1 MiB and the rise must recover at least
  half the drop. A zero or missing measurement excludes the provider because
  an incomplete scan can look like an empty cache. The trend alone cannot
  tell whether cleanup caused the drop.
- **Settings** — app preferences (also `GET` / `PATCH /api/settings`).

## API (all under `/api`, loopback only)

Fetch `GET /openapi.json` for the request, response, error and event schemas.
`GET /api/capabilities` returns the installed version and command tree.
The scan routes support `older_than=90d` and `sort=age`. Duplicate searches
accept `min_size=100M`. To avoid recording a memory observation use
`GET /api/memory?record=false`.

For task measurements, post `workspace` and optional `worktrees` and
`shared_providers` to `/api/task-disk/baseline`. Post the returned `baseline`
and the same `workspace` to `/api/task-disk/compare` for a path-redacted report.

Preview exact entry IDs using `POST /api/clean/plan`. Submit the selection
and `plan_id` to `POST /api/clean/jobs`. The default transport uses server-sent
events. Set `transport` to `poll` to read pending decisions and the final
audit through `GET /api/clean/jobs/{job_id}`. See the agent guide for the
approval sequence.

Disk:

- `GET /api/health` — liveness probe (the desktop shell waits on this).
- `GET /api/scan` and `GET /api/disk/scan` — run a scan, JSON report.
- `GET /api/disk/duplicates` — on-demand, read-only duplicate search.
- `GET /api/disk/coverage` — unclassified directories and skipped-path details.
- `GET /api/scan/progress` — server-sent events: per-provider progress.
- `GET /api/providers` — registered providers and availability.
- `POST /api/recipe` — build the commented-out cleanup script.
- `GET /api/disk-usage`, `GET /api/snapshots`, `POST /api/snapshots`,
  `GET /api/snapshots/{name}`, `GET /api/diff`, `GET /api/history`,
  `GET /api/dashboard/disk-summary`.

Cleanup reviews and jobs (the wizard backend):

- `POST /api/clean/reviews` — accept suggested provider IDs and return an opaque token.
- `GET /api/clean/reviews/{token}` — load a preview for the local review.
- `POST /api/clean/jobs` — check the selection and prepare a cleanup job.
  With a review token, the selection must still match the reviewed entries.
- `GET /api/clean/jobs/{job_id}/events` — SSE stream of plan, prompts,
  per-entry results.
- `POST /api/clean/jobs/{job_id}/answer` — answer a per-entry prompt.
- `POST /api/clean/jobs/{job_id}/confirm` — final confirmation.
- `POST /api/clean/jobs/{job_id}/cancel` — cancel the job.

Memory: `GET /api/memory`, `/api/memory/history`, `/api/memory/snapshots*`,
`/api/memory/sources`, `/api/memory/providers`, `/api/memory/workloads`,
`POST /api/memory/plan`, `POST /api/memory/actions`.

## Developing the UI

```bash
# One-time: install the SPA dependencies
cd web && bun install --frozen-lockfile && cd ..

# Terminal 1: FastAPI (this repo's backend)
uv run devdoctor serve --port 8731 --no-browser

# Terminal 2: Vite with HMR (proxies /api to 8731)
cd web && bun run dev
```

Open http://localhost:5173. For a production-style run, `./scripts/deploy.sh`
builds the SPA, drops the stale wheel (`uv cache clean devdoctor`), and
reinstalls with the bundle included — run the steps in that order, or just
run the script.
