import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from devdoctor import duplicates
from devdoctor.cli import build_cli
from devdoctor.types import Risk
from tests.conftest import FakeShell


def _write(home: Path, name: str, content: bytes = b"same") -> Path:
    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_hash_only_same_sizes_and_count_unique_inodes(tmp_path, monkeypatch):
    first = _write(tmp_path, "Desktop/a")
    second = _write(tmp_path, "Downloads/renamed")
    third = _write(tmp_path, "github/app/history/item.bin")
    _write(tmp_path, "Downloads/different", b"diff")
    _write(tmp_path, "Movies/unique", b"unique")
    (first.parent / "b").hardlink_to(first)
    big = [_write(tmp_path, f"Pictures/{n}", b"x" * 10) for n in ("a", "b")]
    real = duplicates._digest
    hashed = []

    def record(file):
        hashed.append(file.path)
        return real(file)

    monkeypatch.setattr(duplicates, "_digest", record)
    result = duplicates.find_duplicates(tmp_path, 4)
    assert result.risk == Risk.DANGEROUS
    assert result.files_hashed == len(hashed) == 6
    assert result.repeated_bytes == 18
    assert result.groups == [
        duplicates.DuplicateGroup(10, list(map(str, big)), 10),
        duplicates.DuplicateGroup(4, list(map(str, [first, second, third])), 8),
    ]


def test_exclusions_and_single_hard_link_pair_never_trigger_reads(tmp_path, monkeypatch):
    first = _write(tmp_path, "Documents/a")
    (first.parent / "alias").hardlink_to(first)
    for folder in (
        "node_modules",
        "Caches",
        ".cache",
        ".git",
        ".hidden",
        "Tool.app",
        "env/.venv",
        "vendor/build",
        "x/.terraform",
        "photos.photoslibrary",
    ):
        _write(tmp_path, f"Documents/{folder}/other")
    _write(tmp_path, "elsewhere/file")
    (tmp_path / "Downloads").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    (first.parent / "dirlink").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    (first.parent / "symlink").symlink_to(tmp_path / "elsewhere/file")
    _write(tmp_path, "Documents/small", b"x")
    _write(tmp_path, "Desktop/small", b"x")
    os.mkfifo(tmp_path / "Desktop/pipe")
    monkeypatch.setattr(duplicates, "_digest", lambda _: pytest.fail("unexpected read"))
    result = duplicates.find_duplicates(tmp_path, 4)
    assert not result.groups
    assert result.files_hashed == 0


def test_changed_and_unreadable_files_do_not_create_stale_matches(tmp_path, monkeypatch):
    paths = [_write(tmp_path, f"Music/{name}") for name in "abcde"]
    real = duplicates._digest

    def race(file):
        if file.path == paths[1]:
            paths[0].write_bytes(b"new data")
        if file.path == paths[2]:
            raise PermissionError
        if file.path == paths[3]:
            paths[3].unlink()
            paths[3].symlink_to(paths[4])
        return real(file)

    monkeypatch.setattr(duplicates, "_digest", race)
    result = duplicates.find_duplicates(tmp_path, 4)
    assert result.skipped == 3
    assert result.groups == [duplicates.DuplicateGroup(4, [str(paths[1]), str(paths[4])], 4)]


def test_full_hash_distinguishes_files_with_identical_first_chunk(tmp_path):
    prefix = b"x" * duplicates._CHUNK
    _write(tmp_path, "Movies/first", prefix + b"a")
    _write(tmp_path, "Movies/second", prefix + b"b")
    assert not duplicates.find_duplicates(tmp_path, 1).groups


def test_cli_is_opt_in_and_review_only(tmp_path):
    home = tmp_path / "home"
    name = "a\nunsafe\x1b[31m"
    a = _write(home, "Documents/" + name)
    b = _write(home, "Downloads/b")
    shell = FakeShell()
    runner = CliRunner()
    cli = build_cli(shell)
    assert json.loads(runner.invoke(cli, ["duplicates", "--json"]).output)["groups"] == []
    options = ["duplicates", "--min-size", "4"]
    report = json.loads(runner.invoke(cli, [*options, "--json"]).output)
    assert report["risk"] == "dangerous"
    assert report["groups"] == [{"size_bytes": 4, "paths": [str(a), str(b)], "repeated_bytes": 4}]
    text = runner.invoke(cli, options)
    assert "Review only" in text.output
    assert name not in text.output
    assert runner.invoke(cli, ["duplicates", "--min-size", "0"]).exit_code == 2
    assert runner.invoke(cli, [*options, "--execute"]).exit_code == 2
    assert not shell.calls
    assert a.exists() and b.exists()
