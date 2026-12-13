from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from devdoctor.cli import build_cli
from devdoctor.registry import load_providers
from devdoctor.types import AdviceAction, Risk
from tests.conftest import FakeShell


def _write(path: Path, size: int = 512) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


@pytest.mark.parametrize("custom_xdg", [False, True])
def test_opencode_diagnostic_logs_only_include_known_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, custom_xdg: bool
) -> None:
    default = tmp_path / "home" / ".local" / "share"
    if custom_xdg:
        data = tmp_path / "custom data"
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        _write(default / "opencode" / "log" / "opencode.log")
    else:
        data = default
        monkeypatch.delenv("XDG_DATA_HOME")
        _write(tmp_path / "xdg" / "opencode" / "log" / "opencode.log")

    log = data / "opencode" / "log"
    expected = {
        _write(log / "opencode.log"),
        _write(log / "opencode-local.log"),
        _write(log / "opencode-dev.test_2.log"),
        _write(log / "dev.log"),
        _write(log / "2026-12-04T143012.log"),
    }
    _write(log / "opencode.log.1")
    _write(log / "other.log")
    _write(log / "heap.heapsnapshot")
    _write(log / "opencode-folder.log" / "nested.bin")
    _write(log / "nested" / "opencode.log")
    _write(data / "opencode" / "opencode.db")
    (log / "opencode-symlink.log").symlink_to(log / "opencode.log")
    shell = FakeShell()
    provider = next(p for p in load_providers(shell) if p.name == "opencode-logs")

    assert provider.available()
    assert provider.platforms == ("darwin", "linux")
    assert provider.family == "agents"
    entries = provider.discover()
    assert {entry.path for entry in entries} == expected
    for entry in entries:
        assert entry.footprint_bytes == 512
        assert entry.reclaimable_bytes is None
        assert entry.risk is Risk.DANGEROUS
        assert entry.recipe == []
        [advice] = entry.cleanup_actions()
        assert isinstance(advice, AdviceAction)
        assert "may still be appending" in advice.message
    assert not shell.calls


def test_opencode_logs_ignores_a_symlinked_log_directory(tmp_path: Path) -> None:
    other_log = _write(tmp_path / "other" / "opencode.log")
    log = tmp_path / "xdg" / "opencode" / "log"
    log.parent.mkdir(parents=True)
    log.symlink_to(other_log.parent, target_is_directory=True)
    provider = next(p for p in load_providers(FakeShell()) if p.name == "opencode-logs")

    assert provider.discover() == []


def test_coverage_counts_log_bytes_once_and_keeps_other_files_unclassified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths_yaml = tmp_path / "paths.yaml"
    paths_yaml.write_text("[]\n")
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(paths_yaml))
    monkeypatch.delenv("XDG_DATA_HOME")
    log = tmp_path / "home" / ".local" / "share" / "opencode" / "log"
    current = _write(log / "opencode.log", size=4096)
    (log / "opencode-local.log").hardlink_to(current)
    _write(log / "heap.heapsnapshot", size=8192)

    result = CliRunner().invoke(build_cli(FakeShell()), ["scan", "--coverage", "--json"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert {entry["provider"] for entry in report["entries"]} == {"opencode-logs"}
    assert report["coverage"]["classified_bytes"] == 4096
    assert report["coverage"]["unclassified"] == [
        {"path": str(log.resolve()), "bytes": 8192, "files_only": False}
    ]
