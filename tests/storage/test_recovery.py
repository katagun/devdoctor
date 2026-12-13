"""The store should tolerate partial history, a disappearing snapshot or a failed migration."""

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from tests.storage.test_sqlite_storage import _memory_report, _report

from devdoctor.storage import filesystem, sqlite


def test_file_store_skips_incomplete_reports(tmp_path, monkeypatch):
    store = filesystem.FilesystemStorage(data_dir=tmp_path)
    assert not store.list_memory_snapshots()
    assert filesystem._count_lines(tmp_path / "absent") == 0
    log = store.memory_observations_path()
    log.parent.mkdir()
    log.write_text("\n")
    assert not store.latest_memory_observation()
    log.write_text("[]\ninvalid\n")
    assert not store.latest_memory_observation()
    monkeypatch.setattr(filesystem, "_PRUNE_SLACK", 0)
    assert not store.prune_memory_observations(keep=1)
    report = replace(_memory_report(), consumers=[])
    name = store.write_memory_observation(report, [])
    assert store.load_memory_observation(name).report == report
    assert store.latest_memory_observation().top_consumer_name is None
    with pytest.raises(FileNotFoundError):
        store.load_memory_observation("other")
    store.snapshot_dir().mkdir()
    (store.snapshot_dir() / "bad.json").write_text("broken")
    assert not store.list_disk_snapshots()
    store.memory_snapshots_dir().mkdir()
    (store.memory_snapshots_dir() / "a.json").write_text("broken")
    (store.memory_snapshots_dir() / "b.json").write_text("[]")
    assert not store.list_memory_snapshots()
    with pytest.raises(FileNotFoundError):
        store.load_memory_snapshot("a")


def test_invalid_cached_summaries_and_audit(tmp_path, monkeypatch):
    db = sqlite.SQLiteStorage(tmp_path / "test.db")
    fs = filesystem.FilesystemStorage(data_dir=tmp_path)
    report = _report(datetime.now(UTC))
    db.write_disk_dashboard_summary(report)
    db.append_audit_event({"type": "test"})
    path = fs.disk_dashboard_summary_path()
    path.parent.mkdir()
    for value in ["broken", "[]", '{"total_bytes":false}']:
        path.write_text(value)
        assert fs.load_disk_dashboard_summary() is None
        with db._connect() as conn:
            conn.execute("UPDATE dashboard_cache SET payload_json=?", (value,))
            conn.execute("UPDATE audit_events SET payload_json=?", (value,))
        assert db.load_disk_dashboard_summary() is None
        if value != '{"total_bytes":false}':
            assert not db.read_audit_events()
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=FileNotFoundError))
    assert fs.load_disk_dashboard_summary() is None


def test_sqlite_import_ignores_duplicates_and_missing_snapshot(tmp_path, monkeypatch):
    db = sqlite.SQLiteStorage(tmp_path / "test.db")
    fs = filesystem.FilesystemStorage(data_dir=tmp_path)
    fs.write_disk_snapshot(_report(datetime.now(UTC)))
    fs.append_audit_event({"type": "test"})
    monkeypatch.setattr(fs, "load_disk_snapshot", Mock(side_effect=FileNotFoundError))
    assert db.import_filesystem(fs) == (0, 1)
    assert db.import_filesystem(fs) == (0, 0)
    assert db.prune_auto_disk_snapshots(keep=3) == []


def test_sqlite_observation_retention_and_missing_keys(tmp_path):
    db = sqlite.SQLiteStorage(tmp_path / "test.db")
    report = _memory_report()
    assert db.latest_memory_observation() is None
    key = db.write_memory_observation(report, [])
    assert db.list_memory_observations(since=report.scanned_at, limit=1)[0].id == key
    assert db.latest_memory_observation().id == key
    assert not db.prune_memory_observations(keep=1)
    assert db.prune_memory_observations(keep=0) == [key]
    with pytest.raises(FileNotFoundError):
        db.load_memory_observation(key)
    assert not db.list_memory_snapshots(limit=1)
    with pytest.raises(FileNotFoundError):
        db.load_memory_snapshot("missing")


def test_schema_version_and_transaction_rollback(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    with sqlite3.connect(path) as conn:
        assert sqlite._current_schema_version(conn) == 0
    monkeypatch.setattr(
        sqlite, "_MIGRATIONS", [(1, ["CREATE TABLE partial(id INTEGER)", "bad sql"])]
    )
    with pytest.raises(sqlite3.OperationalError):
        sqlite.SQLiteStorage(path)
    with sqlite3.connect(path) as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name='partial'").fetchall()
