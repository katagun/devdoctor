import asyncio
import threading
from pathlib import Path

import pytest

from devdoctor.storage import build_storage
from devdoctor.types import (
    CleanupOpts,
    CommandAction,
    DeletePathAction,
    Entry,
    Refusal,
    RefusalKind,
    Risk,
    ShellResult,
)
from devdoctor.web.cleanup_runner import CleanupRunner
from devdoctor.web.runner_registry import RunnerRegistry
from tests.test_cleanup_async import _e, _report


@pytest.mark.asyncio
async def test_runner_drives_async_cleanup_to_completion():
    rep = _report(_e("a", "1", 100, recipe=["rm -rf /1"]))

    async def fake_run_line(_argv: tuple[str, ...]) -> ShellResult:
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())

    # consume 'prompt' event, send 'y'
    ev = await runner.events.get()
    assert ev["event"] == "prompt"
    await runner.answer_prompt(entry_id="1", choice="y")

    # consume 'awaiting_confirm' event, send True
    ev = await runner.events.get()
    assert ev["event"] == "awaiting_confirm"
    await runner.answer_confirm(True)

    # consume 'execute_start', 'execute_result', 'done'
    ev = await runner.events.get()
    assert ev["event"] == "execute_start"

    ev = await runner.events.get()
    assert ev["event"] == "execute_result"
    assert ev["data"]["status"] == "ok"

    ev = await runner.events.get()
    assert ev["event"] == "done"

    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_runner_cancel_marks_remaining_skipped():
    rep = _report(
        _e("a", "1", 100, recipe=["rm /1"]),
        _e("a", "2", 200, recipe=["rm /2"]),
    )

    async def fake_run_line(_argv: tuple[str, ...]) -> ShellResult:
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())

    await runner.events.get()  # prompt for entry 1
    await runner.cancel()

    # After cancel, runner emits done with partial results
    saw_done = False
    try:
        while True:
            ev = await asyncio.wait_for(runner.events.get(), timeout=1)
            if ev["event"] == "done":
                saw_done = True
                break
    except TimeoutError:
        pass
    assert saw_done
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_shared_provider_local_id_does_not_cross_route():
    """Roadmap #12 regression: two entries from DIFFERENT providers that share
    the same *provider-local* id must be independently selectable/answerable.

    discovery.scan namespaces ids to "{provider}:{id}", so a docker "images"
    entry and an ollama "images" entry become "docker:images" / "ollama:images".
    We reproduce that here and assert:

    1. Selection isolation — mirroring routes_clean's ``e.id in selected``
       filter with only the docker id selected picks the docker entry ONLY.
       Pre-fix both entries carried the bare id "images", so ``"images" in
       {"images"}`` matched both and swept ollama into the job too.
    2. Execution isolation — running the selected report cleans docker only;
       ollama's recipe never runs and never appears in the results.
    """
    # As scan produces them: globally-unique ids, same bare "images" underneath.
    docker = _e("docker", "docker:images", 100, recipe=["docker-clean"])
    ollama = _e("ollama", "ollama:images", 200, recipe=["ollama-clean"])
    rep = _report(docker, ollama)

    # routes_clean selection: user picks only the docker entry.
    selected = {"docker:images"}
    rep.entries = [e for e in rep.entries if e.id in selected]
    assert [e.provider for e in rep.entries] == ["docker"]  # ollama not swept in

    executed: list[tuple[str, ...]] = []

    async def fake_run_line(argv: tuple[str, ...]) -> ShellResult:
        executed.append(argv)
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())

    ev = await runner.events.get()
    assert ev["event"] == "prompt"
    assert ev["data"]["entry_id"] == "docker:images"

    # Answering with the stale *bare* id must NOT resolve the prompt: routing
    # keys are namespaced, so a bare/foreign id can never cross-route.
    await runner.answer_prompt(entry_id="images", choice="y")
    await runner.answer_prompt(entry_id="ollama:images", choice="y")
    assert not runner._pending_prompts["docker:images"].done()

    # The correct namespaced id resolves it.
    await runner.answer_prompt(entry_id="docker:images", choice="y")

    ev = await runner.events.get()
    assert ev["event"] == "awaiting_confirm"
    await runner.answer_confirm(True)

    results = await asyncio.wait_for(task, timeout=1)

    # Only docker's recipe ran; ollama was never touched.
    assert executed == [("docker-clean",)]
    assert [r.entry_id for r in results] == ["docker:images"]


def test_registry_single_active_job():
    reg: RunnerRegistry[object] = RunnerRegistry()
    runner = reg.create(object)  # factory returns a stand-in
    assert reg.active() is runner

    # second create while active -> RuntimeError / None depending on API
    with pytest.raises(RuntimeError):
        reg.create(object)

    reg.release(runner)
    assert reg.active() is None


@pytest.mark.asyncio
async def test_runner_multi_entry_attributes_events_to_correct_entry():
    """Guards against a former bug where _current_entry got stale."""
    rep = _report(
        _e("a", "A", 100, recipe=["cmd-A"]),
        _e("a", "B", 200, recipe=["cmd-B"]),
    )

    async def fake_run_line(_argv: tuple[str, ...]) -> ShellResult:
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())

    # prompt + answer for A
    ev = await runner.events.get()
    assert ev["event"] == "prompt" and ev["data"]["entry_id"] == "A"
    await runner.answer_prompt(entry_id="A", choice="y")

    # prompt + answer for B
    ev = await runner.events.get()
    assert ev["event"] == "prompt" and ev["data"]["entry_id"] == "B"
    await runner.answer_prompt(entry_id="B", choice="y")

    # confirm
    ev = await runner.events.get()
    assert ev["event"] == "awaiting_confirm"
    await runner.answer_confirm(True)

    # Collect all execute_start events and verify their entry_ids
    starts: list[str] = []
    while True:
        ev = await runner.events.get()
        if ev["event"] == "execute_start":
            starts.append(ev["data"]["entry_id"])
        if ev["event"] == "done":
            break

    # Both entries should have an execute_start event with their own id.
    assert set(starts) == {"A", "B"}
    await asyncio.wait_for(task, timeout=1)


async def test_refresh_scope_includes_failed_commands_and_excludes_skipped_providers():
    rep = _report(
        _e("attempted", "attempted:1", 100, recipe=["cache-prune"]),
        _e("skipped", "skipped:2", 200, recipe=["skip-me"]),
    )
    refreshed: list[frozenset[str]] = []

    async def fake_run_line(argv: tuple[str, ...]) -> ShellResult:
        assert argv == ("cache-prune",)
        return ShellResult(1, "", "failed after changing the cache")

    def refresh(names: frozenset[str]) -> dict:
        refreshed.append(names)
        return {"providers": list(names), "entries": [], "started_at": None}

    runner = CleanupRunner(
        report=rep,
        opts=CleanupOpts(execute=True),
        run_line=fake_run_line,
        refresh_providers=refresh,
    )
    task = asyncio.create_task(runner.run())
    for entry, choice in zip(rep.entries, ("y", "n"), strict=True):
        assert (await runner.events.get())["event"] == "prompt"
        await runner.answer_prompt(entry.id, choice)
    assert (await runner.events.get())["event"] == "awaiting_confirm"
    await runner.answer_confirm(True)

    done = (await _events_until_done(runner))[-1]["data"]
    assert refreshed == [frozenset({"attempted"})]
    assert done["provider_refresh"]["providers"] == ["attempted"]
    assert {result.status for result in await task} == {"error", "skipped"}


def _worktree_owner() -> Entry:
    path = "/p/wt/feature"
    return Entry(
        provider="git-worktrees",
        id=f"git-worktrees:{path}",
        path=Path(path),
        label="app/feature · integrated",
        size_bytes=1_000,
        mtime=None,
        risk=Risk.RECLAIMABLE,
        recipe=[],
        actions=(CommandAction(("git", "-C", "/p/app", "worktree", "remove", path)),),
    )


async def _approve_and_confirm(runner: CleanupRunner, entry_id: str) -> None:
    assert (await runner.events.get())["event"] == "prompt"
    await runner.answer_prompt(entry_id=entry_id, choice="y")
    assert (await runner.events.get())["event"] == "awaiting_confirm"
    await runner.answer_confirm(True)


async def _events_until_done(runner: CleanupRunner) -> list[dict]:
    events = [await asyncio.wait_for(runner.events.get(), timeout=5)]
    while events[-1]["event"] != "done":
        events.append(await asyncio.wait_for(runner.events.get(), timeout=5))
    return events


async def test_runner_skips_a_worktree_its_verifier_refuses():
    owner = _worktree_owner()
    loop_thread = threading.get_ident()
    verifier_threads: list[int] = []

    async def fake_run_line(_argv):
        raise AssertionError("no command may run")

    def verify(entry):
        verifier_threads.append(threading.get_ident())
        return Refusal(RefusalKind.CHANGED, "not integrated")

    runner = CleanupRunner(
        report=_report(owner), opts=CleanupOpts(execute=True), run_line=fake_run_line, verify=verify
    )
    task = asyncio.create_task(runner.run())
    await _approve_and_confirm(runner, owner.id)
    events = await _events_until_done(runner)
    results = await task

    assert len(verifier_threads) == 1
    assert verifier_threads[0] != loop_thread  # verification never blocks the event loop
    assert [r.status for r in results] == ["skipped"]
    assert [(r["status"], r["message"]) for r in events[-1]["data"]["results"]] == [
        ("skipped", "changed since the scan: not integrated; rescan before cleaning")
    ]


async def test_cancelling_while_verification_runs_never_removes_the_worktree():
    owner = _worktree_owner()
    started = threading.Event()
    release = threading.Event()
    ran: list[tuple[str, ...]] = []

    async def fake_run_line(argv):
        ran.append(argv)
        return ShellResult(0, "", "")

    def verify(entry):
        started.set()
        release.wait(timeout=5)

    runner = CleanupRunner(
        report=_report(owner), opts=CleanupOpts(execute=True), run_line=fake_run_line, verify=verify
    )
    runner._task = asyncio.create_task(runner.run())
    await _approve_and_confirm(runner, owner.id)
    assert await asyncio.to_thread(started.wait, 5)

    await runner.cancel()
    release.set()
    events = await _events_until_done(runner)
    with pytest.raises(asyncio.CancelledError):
        await runner._task

    assert ran == []
    assert "execute_start" not in [event["event"] for event in events]
    assert events[-1]["data"]["cancelled"] is True


async def test_web_audit_event_names_its_source_and_plan():
    entry = _e("a", "1", 100, recipe=["rm -rf /1"])
    rep = _report(entry)

    async def fake_run_line(_argv: tuple[str, ...]) -> ShellResult:
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())
    await _approve_and_confirm(runner, entry.id)
    await _events_until_done(runner)
    results = await task
    assert [r.status for r in results] == ["ok"]

    events = build_storage().read_audit_events(limit=1)
    assert events[0]["source"] == "web"
    assert events[0]["job_id"] == runner.id
    assert [p["entry_id"] for p in events[0]["plan"]] == [entry.id]
    assert events[0]["results"][0]["provider"] == entry.provider


@pytest.mark.asyncio
async def test_runner_bundle_approval_resolves_covered_snapshots_without_executing():
    """Time Machine rule over the web runner: ticking the bundle plus its
    snapshots resolves the snapshots as skipped-covered — never executed."""
    from devdoctor.types import CommandAction, DiskUsage

    provider = "time-machine-local-snapshots"
    # The count is the snapshots the bundle deletes (2 of 3), not the total.
    bundle_label = "Time Machine local snapshots, all but the newest (2)"
    timestamps = ("2026-09-01-000001", "2026-09-02-000001", "2026-09-03-000001")
    snaps = [
        Entry(
            provider=provider,
            id=f"snapshot-{ts}",
            path=None,
            label=f"Time Machine local snapshot {ts}",
            size_bytes=0,
            mtime=None,
            risk=Risk.RECLAIMABLE,
            recipe=[f"tmutil deletelocalsnapshots {ts}"],
            usage=DiskUsage(None, None),
            actions=(CommandAction(("tmutil", "deletelocalsnapshots", ts)),),
        )
        for ts in timestamps
    ]
    bundle = Entry(
        provider=provider,
        id="all-but-newest",
        path=None,
        label=bundle_label,
        size_bytes=0,
        mtime=None,
        risk=Risk.RECLAIMABLE,
        recipe=[f"tmutil deletelocalsnapshots {ts}" for ts in timestamps],
        usage=DiskUsage(None, None),
        actions=tuple(a for s in snaps for a in s.actions),
        covers=tuple(s.id for s in snaps),
    )
    # Scan order puts the unmeasured bundle last, as a real scan would.
    rep = _report(*snaps, bundle)

    executed: list[tuple[str, ...]] = []

    async def fake_run_line(argv: tuple[str, ...]) -> ShellResult:
        executed.append(argv)
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())

    # Only the bundle is ever prompted, despite all ids being selected.
    ev = await runner.events.get()
    assert ev["event"] == "prompt" and ev["data"]["entry_id"] == "all-but-newest"
    await runner.answer_prompt(entry_id="all-but-newest", choice="y")

    ev = await runner.events.get()
    assert ev["event"] == "awaiting_confirm"
    await runner.answer_confirm(True)

    results = await asyncio.wait_for(task, timeout=5)
    by_id = {r.entry_id: r for r in results}
    assert by_id["all-but-newest"].status == "ok"
    for s in snaps:
        assert by_id[s.id].status == "skipped"
        assert by_id[s.id].message == f"covered by {bundle_label}"
    # Only the bundle's commands ran; no per-snapshot command ever executed.
    assert executed == [tuple(a.argv) for s in snaps for a in s.actions]


def _free_bytes_sequence(monkeypatch, *values: int):
    """Stand in for the two disk readings a job takes: before it runs, and after."""
    from devdoctor import cleanup_audit

    remaining = list(values)
    monkeypatch.setattr(cleanup_audit, "free_bytes", lambda: remaining.pop(0))


@pytest.mark.asyncio
async def test_done_reports_the_measured_free_space_and_whether_it_lagged(monkeypatch, tmp_path):
    """The web summary used to show only the estimate: 18 GB "reclaimed" while local
    snapshots held every block and free space did not move."""
    entry = _e("a", "1", 500_000_000, recipe=["rm -rf /1"])
    rep = _report(entry)
    from dataclasses import replace
    from types import SimpleNamespace

    from devdoctor import cleanup_audit

    cache = tmp_path / "cache"
    cache.mkdir()
    rep.entries[0] = replace(entry, path=cache)
    monkeypatch.setattr(cleanup_audit, "free_bytes", lambda: None)
    values = iter([10_000_000_000, 10_050_000_000])
    monkeypatch.setattr(
        cleanup_audit.shutil, "disk_usage", lambda _: SimpleNamespace(free=next(values))
    )

    async def fake_run_line(_argv: tuple[str, ...]) -> ShellResult:
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())
    await _approve_and_confirm(runner, entry.id)
    done = (await _events_until_done(runner))[-1]["data"]
    await asyncio.wait_for(task, timeout=1)

    assert done["free_before_bytes"] == 10_000_000_000
    assert done["free_after_bytes"] == 10_050_000_000
    # 50 MB released of 500 MB deleted: the blocks are being held.
    assert done["free_space_lagged"] is True

    audit = build_storage().read_audit_events(limit=1)[0]
    assert audit["free_before_bytes"] == 10_000_000_000
    assert audit["free_after_bytes"] == 10_050_000_000


@pytest.mark.asyncio
async def test_a_cancelled_job_still_reports_its_free_space_readings(monkeypatch):
    rep = _report(_e("a", "1", 100, recipe=["rm /1"]))
    _free_bytes_sequence(monkeypatch, 10_000_000_000, 10_000_000_000)

    async def fake_run_line(_argv: tuple[str, ...]) -> ShellResult:
        return ShellResult(0, "", "")

    runner = CleanupRunner(report=rep, opts=CleanupOpts(execute=True), run_line=fake_run_line)
    task = asyncio.create_task(runner.run())
    # The route hands the runner its task; that is what lets cancel() interrupt it.
    runner._task = task
    await runner.events.get()  # prompt for entry 1
    await runner.cancel()
    done = (await _events_until_done(runner))[-1]["data"]
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1)

    assert done["cancelled"] is True
    assert done["free_before_bytes"] == 10_000_000_000
    assert done["free_after_bytes"] == 10_000_000_000
    assert done["free_space_lagged"] is False


@pytest.mark.asyncio
async def test_a_job_whose_snapshot_delete_was_refused_is_audited_as_failed(monkeypatch):
    """The audit said "ok" for jobs where tmutil refused every delete (no root)."""
    from devdoctor.types import DiskUsage

    ts = "2026-09-27-094139"
    entry = Entry(
        provider="time-machine-local-snapshots",
        id=f"snapshot-{ts}",
        path=None,
        label=f"Time Machine local snapshot {ts}",
        size_bytes=0,
        mtime=None,
        risk=Risk.RECLAIMABLE,
        recipe=[f"tmutil deletelocalsnapshots {ts}"],
        usage=DiskUsage(None, None),
        actions=(CommandAction(("tmutil", "deletelocalsnapshots", ts)),),
    )
    _free_bytes_sequence(monkeypatch, 21_822_849_024, 21_800_775_680)

    async def refusing_run_line(_argv: tuple[str, ...]) -> ShellResult:
        return ShellResult(1, "", f"Failed to delete local snapshot '{ts}'\n")

    runner = CleanupRunner(
        report=_report(entry), opts=CleanupOpts(execute=True), run_line=refusing_run_line
    )
    task = asyncio.create_task(runner.run())
    await _approve_and_confirm(runner, entry.id)
    done = (await _events_until_done(runner))[-1]["data"]
    await asyncio.wait_for(task, timeout=1)

    [result] = done["results"]
    assert result["status"] == "error"
    assert "sudo tmutil deletelocalsnapshots /" in result["message"]
    audit = build_storage().read_audit_events(limit=1)[0]
    assert audit["outcome"] == "failed"


async def test_late_git_marker_in_second_target_blocks_both_web_deletions(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    entry = Entry(
        provider="test",
        id="group",
        path=tmp_path,
        label="group",
        size_bytes=100,
        mtime=None,
        risk=Risk.SAFE,
        recipe=[],
        actions=(DeletePathAction(first), DeletePathAction(second)),
    )

    async def no_command(_argv):
        raise AssertionError("no command may run")

    runner = CleanupRunner(
        report=_report(entry), opts=CleanupOpts(execute=True, yes_safe=True), run_line=no_command
    )
    task = asyncio.create_task(runner.run())
    assert (await runner.events.get())["event"] == "awaiting_confirm"
    (second / ".git").write_text("gitdir: /elsewhere")
    await runner.answer_confirm(True)
    [result] = await asyncio.wait_for(task, timeout=5)
    assert result.status == "skipped"
    assert result.freed_bytes == 0
    assert str(second) in result.message
    events = await _events_until_done(runner)
    assert [event["event"] for event in events] == ["execute_result", "done"]
    assert events[0]["data"]["status"] == "skipped"
