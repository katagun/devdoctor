---
name: devdoctor
description: Diagnose low disk space or a no-space-left build or install failure on macOS or Linux with DevDoctor. Use for a read-only summary of large caches, reclaim estimates, or disk changes between two points in a task.
---

# DevDoctor disk diagnosis

From the directory where the build or install failed, run the compact
read-only diagnosis once.

```sh
devdoctor diagnose --json
```

If the installed version lacks the `diagnose` command or the binary is
missing, run the bundled reporter with Python 3. Resolve the script from
this skill's directory and keep the working directory on the affected volume.

```sh
python3 "<skill directory>/scripts/diagnose.py"
```

Both routes return a compact summary. The fallback runs
`devdoctor scan --json` locally and filters its output. Use only the summary
in the conversation. For local drill-down, point the user to the Disk page
or `devdoctor scan` in their terminal.

- Start with the free space on the working directory's volume. Recommend
  reviewing the largest relevant `review` findings on that volume. The scan
  covers configured providers and can also see data on other volumes.
  If free space is ample, say the scan didn't reproduce the shortage. The
  current reading can't tell whether space changed or another volume was full.
- Distinguish footprint from estimated reclaim. Present a null reclaim
  estimate for a reviewable entry as **Unknown**. Use bytes or binary units
  (MiB, GiB). Mention advice-only items as guidance and leave restricted
  items out of cleanup recommendations.
- Explain partial results when the scan reports diagnostics or skipped paths.
  A provider scan doesn't size unclassified directories. Disk coverage
  details are available locally if the report doesn't explain the shortage.
- If the reporter returns `unavailable`, use its reason to give a short next
  step. For a missing binary, point to the
  [DevDoctor release](https://github.com/katagun/devdoctor/releases) and ask
  the user to run the diagnosis on the affected machine with `devdoctor` on
  PATH. For a failure or timeout, suggest running a local scan to see details.

Keep the diagnosis read-only even when the user asks what they can remove.
Do not run cleanup, create a snapshot or recipe file, or fetch raw paths,
logs, or transcripts into the conversation. Refer to the workspace volume
without printing the working directory or other absolute paths in the reply.
Show recommendations for the user to review in DevDoctor.

## Open recommendations in local review

When the user asks to review your suggestions, use only provider IDs from
the reporter. Use the port shown by the running local DevDoctor web UI.

```sh
devdoctor review --port 8731 --provider pip-cache --provider pnpm-store
```

When diagnosis includes a `review_id`, add `--review-id` with that exact
value for each requested finding and include only its matching providers.
If a finding changed, diagnose again. Never broaden an exact review to a
provider-wide review after a mismatch. The ID grants no approval.

Give the user the printed link. Add `--open` if they ask you to open it.
The link takes them to a preview where they choose what to confirm. If the
UI is stopped, ask the user to start it with `devdoctor serve --port 8731`
and then create a new link. If the UI is running but the agent sandbox
blocks loopback, give the user the review command to run in a local terminal.
Keep their sandbox settings intact. If review links are unavailable, use
the local Disk page.

## Compare disk use over a task

When asked to track a task's disk use, run `devdoctor task-disk baseline`
from the affected workspace before the task. Add `--worktree PATH` for each
linked checkout involved in the task. Save the printed baseline ID. After
the task, run `devdoctor task-disk compare --from BASELINE --json` from the
same workspace.

Describe the workspace, included worktrees, and shared caches separately.
These are observed changes during an interval. A build or another process
can contribute. Call out unknown measurements and scope changes. The user
can run with `--details` locally to see paths. If the baseline is missing,
explain that a new baseline can track future changes.
