"""Ensure empty, inaccessible and rotating cache data stays out of cleanup plans."""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from devdoctor.providers import tool_caches as caches
from tests.conftest import FakeShell


def test_empty_cache_directories(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CARGO_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    for name in (
        "registry/cache",
        "cache",
        "Library/Application Support/Codex/WasmTtsEngine",
        "empty",
    ):
        (tmp_path / name).mkdir(parents=True)
    for attr in ("node_compile_cache_directories", "npm_plugin_stores", "agent_directories"):
        monkeypatch.setattr(caches._openclaw, attr, lambda: [tmp_path / "empty"])
    for cls in (
        caches.CargoCacheProvider,
        caches.CodexCliStorageProvider,
        caches.CodexDesktopComponentDataProvider,
        caches.OpenClawNodeCompileCacheProvider,
        caches.OpenClawNpmPluginPackagesProvider,
        caches.OpenClawTranscriptBackupsProvider,
    ):
        assert not cls(FakeShell()).discover()


@pytest.fixture
def cache_files(tmp_path, monkeypatch):
    for name in (
        "downloads/agent-host-1.2.3-linux-x86_64",
        "log/opencode.log",
        "logs/gateway.log",
        "logs/gateway.err.log",
        "sessions/abc.jsonl.bak-1-1234567890123",
    ):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
    monkeypatch.setattr(caches, "_grok_home", lambda: tmp_path)
    monkeypatch.setattr(caches, "_opencode_data_dir", lambda: tmp_path)
    monkeypatch.setattr(caches._openclaw, "state_directories", lambda: [tmp_path])
    monkeypatch.setattr(caches._openclaw, "agent_directories", lambda: [tmp_path])
    monkeypatch.setattr(sys, "platform", "linux")
    return tmp_path


def test_empty_files_and_symlinked_downloads(cache_files, monkeypatch):
    shell = FakeShell()
    provider = caches.GrokBuildCliBinariesProvider(shell)
    assert not provider.discover()
    monkeypatch.setattr(caches, "_grok_home", lambda: cache_files / "other")
    (cache_files / "other").mkdir()
    (cache_files / "other/downloads").symlink_to(cache_files / "downloads")
    assert not provider.discover()
    assert not caches.OpenCodeLogsProvider(shell).discover()
    assert not caches.OpenClawGatewayLogsProvider(shell).discover()


@pytest.mark.parametrize("operation", ["iterdir", "lstat"])
def test_unreadable_or_rotated_files(cache_files, monkeypatch, operation):
    original = Path.lstat

    def fail_file(path):
        if path.name == "gateway.err.log":
            raise FileNotFoundError
        if path.is_file():
            raise PermissionError
        return original(path)

    monkeypatch.setattr(
        Path, operation, fail_file if operation == "lstat" else Mock(side_effect=PermissionError)
    )
    for cls in (
        caches.GrokBuildCliBinariesProvider,
        caches.OpenCodeLogsProvider,
        caches.OpenClawGatewayLogsProvider,
        caches.OpenClawTranscriptBackupsProvider,
    ):
        provider = cls(FakeShell())
        assert not provider.discover()
        assert provider.diagnostics
