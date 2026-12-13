"""Exercise sparse, unreadable and changing files without touching the host's data."""

import sqlite3
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from devdoctor.providers import (
    agent_sessions as sessions,
)
from devdoctor.providers import (
    huggingface,
    large_files,
    lm_studio,
    ollama,
    time_machine,
    venv,
)
from devdoctor.types import ShellResult
from tests.conftest import FakeShell


def test_incomplete_transcripts(tmp_path, monkeypatch):
    shell = FakeShell()
    uid = str(uuid4())
    (tmp_path / f"rollout-2025-10-01T01-01-01-{uid}.jsonl").symlink_to("missing")
    assert not sessions.CodexSessionsProvider._records(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    (tmp_path / "config.toml").write_text("sqlite_home = false")
    assert sessions.CodexRuntimeStateProvider(shell)._sqlite_home() == tmp_path
    project = tmp_path / "project"
    project.mkdir()
    (project / f"{uuid4()}.jsonl").symlink_to("missing")
    (project / f"{uuid4()}.jsonl").touch()
    (project / f"{uid}.jsonl").touch()
    (project / uid).mkdir()
    records = sessions.ClaudeCodeSessionsProvider(shell)._records(tmp_path)
    assert len(records) == 2
    # When the sibling vanishes during sizing, fall back to the transcript's mtime.
    from devdoctor.sizer import SizeResult

    transcript = project / f"{uid}.jsonl"
    monkeypatch.setattr(sessions, "size_many", lambda _: [SizeResult(0, (project / uid,), ())])
    provider = sessions.ClaudeCodeSessionsProvider(shell)
    [record] = [r for r in provider._records(tmp_path) if transcript in r.paths]
    assert record.mtime == transcript.stat().st_mtime
    assert provider.diagnostics
    db = tmp_path / "opencode.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE session (time_updated); INSERT INTO session VALUES (NULL), ('bad'), (12);"
    )
    conn.close()
    assert sessions.OpenCodeSessionsProvider(shell)._session_mtimes(db) == [12]


def test_missing_session_files(tmp_path, monkeypatch):
    provider = sessions.OpenClawSessionsProvider(FakeShell())
    assert not provider._history(tmp_path / "missing", 0, "review")
    (tmp_path / "!bad.jsonl").touch()
    (tmp_path / "valid.jsonl").touch()
    lstat = Mock(side_effect=FileNotFoundError)
    monkeypatch.setattr(Path, "lstat", lstat)
    assert not provider._history(tmp_path, 0, "review")
    lstat.assert_called_once()


def test_walk_failures(tmp_path, monkeypatch):
    (tmp_path / "child").mkdir()

    def walk(root, *, followlinks, onerror):
        onerror(PermissionError())
        dirs = ["vanished", "child"]
        yield str(root), dirs, ["lost"]
        assert not dirs
        yield str(root / "very" / "deep"), ["subfolder"], []

    monkeypatch.setattr(venv.os, "walk", walk)
    monkeypatch.setattr(venv.DepthBudget, "allows", lambda self, path, depth: path == str(tmp_path))
    assert not venv._find_venvs(tmp_path, -1)
    assert not list(large_files._walk_for_large_files(tmp_path, -1))
    assert large_files._human(1024**5) == "1PB"


def test_disappearing_roots_and_envs(tmp_path, monkeypatch):
    monkeypatch.setattr(venv, "_SCAN_ROOTS", [str(tmp_path)])
    monkeypatch.setattr(large_files, "_DEFAULT_ROOTS", [str(tmp_path)])
    provider = venv.VenvProvider(FakeShell())
    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", Mock(side_effect=PermissionError))
        assert not provider.discover()
        assert not large_files.LargeFilesProvider(FakeShell()).discover()
    monkeypatch.setattr(venv, "_find_venvs", lambda *_: [tmp_path / "missing", tmp_path])
    assert not provider.discover()


def test_unknown_hub_entries_and_manifest_sources(tmp_path, monkeypatch):
    shell = FakeShell()
    monkeypatch.setenv("HOME", str(tmp_path))
    pointer = tmp_path / ".lmstudio-home-pointer"
    pointer.touch()
    fallback = tmp_path / ".cache/lm-studio"
    assert lm_studio._resolve_home() == fallback
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", Mock(side_effect=PermissionError))
        assert lm_studio._resolve_home() == fallback
    monkeypatch.setattr(huggingface, "_hub_dir", lambda: tmp_path)
    model = tmp_path / "publisher/model"
    model.mkdir(parents=True)
    (model.parent / "empty").mkdir()
    assert not huggingface.HuggingFaceProvider(shell).discover()
    manifest = model / "model.yaml"
    assert not lm_studio._repos_from_manifest(manifest)
    manifest.write_text(
        "base: [null, {sources: [null, {type: huggingface}, {type: huggingface, user: org, repo: missing}]}]"
    )
    assert lm_studio._repos_from_manifest(manifest) == [("org", "missing")]
    [entry] = lm_studio._scan_hub(tmp_path, lm_studio.LMStudioProvider(shell))
    assert entry.path == model


def test_ollama_manifest_disappears(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama, "_models_dir", lambda: tmp_path / "missing")
    provider = ollama.OllamaProvider(FakeShell())
    assert not provider._walk_models_dir()
    assert ollama._manifest_path("") is None
    assert ollama._manifest_path("org/model:latest") is None
    assert ollama._manifest_path("registry/org/model:latest") is None
    assert ollama._parse_size("?") == 0
    monkeypatch.setattr(ollama, "_manifest_path", lambda _: tmp_path / "missing")
    [entry] = provider._parse_list("NAME  ID  SIZE  MODIFIED\nbad\nmodel  123  3 GB  yesterday\n")
    assert entry.mtime is None


def test_time_machine_bad_dates_and_no_bundle():
    output = "com.apple.TimeMachine.2025-02-31-120000.local\ncom.apple.TimeMachine.2025-02-01-120000.local\n"
    shell = FakeShell()
    shell.responses[tuple(time_machine._LIST_ARGV)] = ShellResult(0, output, "")
    [entry] = time_machine.TimeMachineSnapshotsProvider(shell).discover()
    assert "2025-02-01" in entry.id
