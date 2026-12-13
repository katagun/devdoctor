"""Check partial reports, legacy snapshots and filesystem races on local fixtures."""

from __future__ import annotations

import asyncio
import io
import json
import os
import stat
import time
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from rich.console import Console
from starlette.requests import Request

from devdoctor import (
    cleanup,
    cleanup_audit,
    config,
    coverage,
    dashboard,
    discovery,
    duplicates,
    history,
    history_log,
    registry,
    rendering,
    review,
    sizer,
    types,
    units,
)
from devdoctor.web import routes_scan
from devdoctor.web.cleanup_runner import CleanupRunner
from devdoctor.web.scan_progress import ScanProgressHub
from tests.conftest import FakeShell
from tests.test_agent_interfaces import invoke
from tests.test_cleanup import _e, _report


def test_legacy_entries_and_hardlink_repetition():
    with pytest.raises(ValueError):
        types.CommandAction(())
    for raw in [None, {"kind": "command", "argv": []}, {"kind": "unknown"}]:
        assert types.cleanup_action_from_dict(raw) is None
    assert types.legacy_recipe_actions(["'", " ", "test"]) == (types.CommandAction(("test",)),)
    assert types.Coverage.from_dict({"classified_bytes": 1}) is None
    link = types.HardlinkRecord(1, 1, 50, 1, ("a",))
    report = _report(replace(_e("p", "a", 50), hardlinks=(link, link)))
    assert report.total_footprint_bytes() == report.total_reclaimable_bytes() == 50
    assert units.human_bytes(1024**5) == "1.0P"


def test_legacy_dashboard_data():
    assert dashboard._dict_rows(None) == []
    with pytest.raises(ValueError):
        dashboard._risk_value("invalid")
    for bad in [True, {}]:
        with pytest.raises(ValueError):
            dashboard._int_value(bad)
    assert dashboard._int_value("23") == 23
    assert dashboard._optional_int(None) is None


def test_snapshot_write_failure_and_retention(tmp_path, monkeypatch):
    root = tmp_path / "snapshots"
    assert not history.latest_snapshots(root)
    report = _report()
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            history.write_snapshot(report, root)
    assert not list(root.iterdir())
    name = history.write_snapshot(report, root)
    assert history.latest_snapshots(root) == [name]
    monkeypatch.setattr(Path, "unlink", Mock(side_effect=PermissionError))
    assert not history.prune_snapshots(root, report.kind, 0)
    log = tmp_path / "audit"
    log.write_text('\n[]\n{"at":"x"}\n')
    assert history_log.read_events(path=log) == [{"at": "x"}]
    assert config.update_app_settings(config.default_app_settings(), data_dir=root).data_dir == root
    monkeypatch.setattr(cleanup_audit.shutil, "disk_usage", Mock(side_effect=OSError))
    assert cleanup_audit.free_bytes() is None


@pytest.mark.parametrize("body", ["name: example", "- string"])
def test_malformed_catalogue(tmp_path, monkeypatch, body):
    file = tmp_path / "providers.yaml"
    file.write_text(body)
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(file))
    with pytest.raises(ValueError, match=r"provider|mapping"):
        registry.load_providers(FakeShell())


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (400, b""),
        (502, b""),
        (201, b"x"),
        (201, b'{"token":"bad"}'),
        (201, b'{"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'),
    ],
)
def test_review_protocol(monkeypatch, status, payload):
    conn = Mock()
    conn.getresponse.return_value = Mock(status=status, read=Mock(return_value=payload))
    monkeypatch.setattr(review.http.client, "HTTPConnection", Mock(return_value=conn))
    valid = b"aaaaa" in payload
    result = invoke(
        FakeShell(), "review", "--port", "8731", "--provider", "caches", code=0 if valid else 1
    )
    assert ("url" in result) == valid
    conn.close.assert_called_once()


def test_disappearing_files_and_cross_device_paths(tmp_path, monkeypatch):
    broken = Mock(path="gone", stat=Mock(side_effect=FileNotFoundError))
    mount = Mock(
        path="remote",
        stat=Mock(return_value=SimpleNamespace(st_dev=-1, st_ino=1, st_mode=stat.S_IFDIR)),
    )
    mount.name = "remote"
    broken.name = "gone"
    symlink = Mock(
        stat=Mock(return_value=SimpleNamespace(st_mode=stat.S_IFLNK)),
        is_dir=Mock(side_effect=OSError),
    )
    assert sizer._entry_stat(symlink, []) is not None
    with monkeypatch.context() as patch:
        listing = MagicMock()
        listing.__iter__.return_value = [mount, broken, broken]
        patch.setattr(os, "scandir", lambda _: listing)
        patch.setattr(coverage, "_SKIPPED_SAMPLE_LIMIT", 1)
        row = coverage._list("root", frozenset(), 1)
        assert row.unreadable == 2 and len(row.unreadable_paths) == 1
        assert not row.subdirectories
        assert not sizer._size_directory(tmp_path, tmp_path.stat(), frozenset()).allocated_bytes
    with monkeypatch.context() as patch:
        patch.setattr(duplicates, "_listing", lambda _: nullcontext([mount, broken]))
        assert duplicates._collect(tmp_path, 1, 1, []) == 1
    assert duplicates._collect(tmp_path / "missing", 1, 1, []) == 1
    assert not duplicates._utf8_path("\udcff")
    with pytest.raises(ValueError):
        duplicates.find_duplicates(tmp_path, 0)
    monkeypatch.setattr(Path, "lstat", Mock(side_effect=PermissionError))
    assert duplicates.find_duplicates(tmp_path, 1).skipped > 0


def test_duplicate_file_short_reads_and_replacements(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    path = downloads / "a"
    path.write_bytes(b"x" * 4096)
    (downloads / "b").write_bytes(path.read_bytes())
    candidate = duplicates._Candidate(path, path.stat())
    with monkeypatch.context() as patch:
        patch.setattr(duplicates, "allocated_bytes", lambda _: 0)
        assert duplicates.find_duplicates(tmp_path, 1).skipped == 2
    with monkeypatch.context() as patch:
        patch.setattr(duplicates, "_unchanged", Mock(side_effect=[True, False]))
        assert not duplicates.find_duplicates(tmp_path, 1).groups
    path.write_bytes(b"")
    assert duplicates._digest(candidate) is None
    monkeypatch.setattr(duplicates._Candidate, "matches", lambda *_: True)
    assert duplicates._digest(candidate) is None
    path.unlink()
    assert not duplicates._unchanged(candidate)


def test_coverage_drill_down_is_bounded(tmp_path):
    root = tmp_path / "outer"
    deep = root.joinpath(*(["level"] * (coverage._NARROW_LEVELS + 1)))
    deep.mkdir(parents=True)
    (deep / "data").write_bytes(b"x" * 8192)
    (tmp_path / "empty").mkdir()
    entries = [
        replace(_e("p", "x", 1), path=None),
        replace(_e("p", "y", 1), path=tmp_path / "gone"),
    ]
    result = coverage.detail(types.Coverage(100, 1), entries, tmp_path, depth=1)
    assert len(result.unclassified) == 1
    assert len(result.unclassified[0].path.relative_to(root).parts) == coverage._NARROW_LEVELS


def test_presenter_without_a_terminal(monkeypatch):
    buf = io.StringIO()
    console = Console(file=buf, width=200)
    presenter = rendering.CleanupPresenter(console)
    presenter.scan_progress(discovery.ProviderFinished(types.ProviderTiming("p", 0, 0, 0)))
    entry = replace(_e("p", "a", 1, recipe=["sample"] * 10), path=None)
    report = _report(entry)
    report.diagnostics = ["issue"] * 10
    report.coverage = types.Coverage(100, 10, (types.Unclassified(Path("/somewhere"), 20),))
    rendering.render_report_table(console, report)
    rendering.render_history_run(console, {})
    presenter.on_event(cleanup.preview(report, types.CleanupOpts()))
    monkeypatch.setattr(rendering.Prompt, "ask", Mock(side_effect=["n", EOFError, EOFError]))
    monkeypatch.setattr(rendering.RichConfirm, "ask", Mock(side_effect=[True, EOFError, EOFError]))
    assert presenter.prompt_choice(entry) == "n"
    assert presenter.prompt_choice(entry) == "unanswered"
    assert presenter.confirm("go?")
    assert not presenter.confirm("go?")
    with presenter.executing():
        assert not presenter.confirm("go?")
        assert presenter.prompt_choice(entry) == "unanswered"
    presenter._clear_status()
    assert "more of the same kind" in buf.getvalue() and "no plan recorded" in buf.getvalue()
    assert rendering._staleness(time.time() - 2 * 86400) == "2d"
    assert rendering._staleness(time.time() - 40 * 86400) == "1mo"


async def test_idle_progress_does_not_repeat(monkeypatch):
    hub = ScanProgressHub()
    request = Request(
        {"type": "http", "app": SimpleNamespace(state=SimpleNamespace(scan_progress=hub))}
    )
    monkeypatch.setattr(routes_scan, "_PROGRESS_POLL_S", 0)
    stream = (await routes_scan.scan_progress(request)).body_iterator
    initial = await anext(stream)
    assert json.loads(initial["data"])["status"] == "idle"
    task = asyncio.create_task(anext(stream))
    for _ in range(3):
        await asyncio.sleep(0)
    assert not task.done()
    hub.observer()(discovery.ScanStarted(()))
    assert json.loads((await task)["data"])["status"] == "done"
    await stream.aclose()


async def test_cancel_before_confirmation_without_an_attached_task():
    runner = CleanupRunner(_report(_e("p", "a", 1)), types.CleanupOpts(execute=True, yes_safe=True))
    task = asyncio.create_task(runner.run())
    assert (await runner.events.get())["event"] == "awaiting_confirm"
    await runner.cancel()
    assert (await task)[0].message == "aborted at confirm"
