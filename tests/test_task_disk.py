from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from devdoctor.cli import build_cli

MIB = 1024 * 1024


def _file(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _provider(tmp_path: Path, monkeypatch, cache: Path) -> None:
    paths = tmp_path / "task-paths.yaml"
    paths.write_text(
        "- name: pip-cache\n"
        "  description: test shared cache\n"
        "  risk: safe\n"
        "  platforms: [darwin, linux]\n"
        f"  paths: [{json.dumps(str(cache))}]\n"
        "  recipe: 'rm -rf {path}'\n"
    )
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(paths))


def _baseline(workspace: Path, *worktrees: Path) -> str:
    args = [
        "task-disk",
        "baseline",
        "--workspace",
        str(workspace),
        "--shared-provider",
        "pip-cache",
    ]
    for worktree in worktrees:
        args.extend(["--worktree", str(worktree)])
    result = CliRunner().invoke(build_cli(), args)
    assert result.exit_code == 0, result.output
    return result.output.strip()


def _compare(workspace: Path, baseline: str, *flags: str):
    return CliRunner().invoke(
        build_cli(),
        ["task-disk", "compare", "--workspace", str(workspace), "--from", baseline, *flags],
    )


def _summary(workspace: Path, baseline: str) -> dict:
    result = _compare(workspace, baseline, "--json")
    assert result.exit_code == 0, result.output
    assert str(workspace) not in result.output
    return json.loads(result.output)


def test_task_comparison_separates_workspace_worktree_and_shared_growth(
    tmp_path, monkeypatch, git_fixture
):
    repo = git_fixture.repository(tmp_path / "private-repo")
    chosen = repo.add_worktree(tmp_path / "private-task", "task")
    unrelated = repo.add_worktree(repo.path / ".worktrees" / "private-unrelated", "other")
    glob_cache = tmp_path / "private-global"
    _provider(tmp_path, monkeypatch, glob_cache)

    built = _file(repo.path / "dist" / "private-output", 2 * MIB)
    local = _file(repo.path / ".cache" / "private-cache", MIB)
    module = repo.path / "packages" / "app"
    (module / "package.json").parent.mkdir(parents=True)
    (module / "package.json").write_text("{}")
    deps = _file(module / "node_modules" / "private-dependency", MIB)
    scratch = _file(chosen.path / "build" / "private-scratch", MIB)
    global_item = _file(glob_cache / "private-package", MIB)

    ref = _baseline(repo.path, chosen.path)
    built.unlink()
    built.parent.rmdir()
    _file(local, 4 * MIB)
    _file(deps, 3 * MIB)
    _file(scratch, 5 * MIB)
    _file(global_item, 7 * MIB)
    _file(unrelated.path / "private-activity", 13 * MIB)

    result = _summary(module, ref)  # A subdirectory resolves to the same Git workspace.
    assert result["included_worktrees"] == 1
    assert result["workspace"]["known_delta_bytes"] == 3 * MIB
    assert {row["area"]: row["delta_bytes"] for row in result["workspace"]["changes"]} == {
        "project cache": 3 * MIB,
        "dist": -2 * MIB,
        "node_modules": 2 * MIB,
    }
    assert result["worktrees"]["changes"] == [
        {"area": "build", "delta_bytes": 4 * MIB, "worktree": 1}
    ]
    assert result["shared_caches"]["changes"] == [
        {"area": "pip-cache", "delta_bytes": 6 * MIB, "worktree": None}
    ]
    assert "during the interval" in result["note"]
    detail = _compare(repo.path, ref, "--details")
    assert detail.exit_code == 0, detail.output
    assert "packages/app/node_modules" in detail.output
    assert str(chosen.path) in detail.output
    assert "private-unrelated" not in detail.output
    # Comparisons read the stored baseline and never add a new one.
    stored = tmp_path / "xdg" / "devdoctor" / "task-snapshots"
    assert [item.name for item in stored.iterdir()] == [ref]
    assert "private-activity" not in (stored / ref).read_text()


def test_task_baseline_rejects_missing_mismatched_and_unrelated_locations(
    tmp_path, monkeypatch, git_fixture
):
    repo = git_fixture.repository(tmp_path / "workspace")
    other = git_fixture.repository(tmp_path / "other-repository")
    _provider(tmp_path, monkeypatch, tmp_path / "shared")
    ref = _baseline(repo.path)

    wrong = _compare(other.path, ref)
    assert wrong.exit_code == 1 and "different workspace" in wrong.output
    missing = _compare(repo.path, ref.replace(ref[:4], "2001", 1))
    assert missing.exit_code == 1 and "Baseline not found" in missing.output
    unsafe = _compare(repo.path, f"../{ref}")
    assert unsafe.exit_code == 1 and "Use the baseline ID" in unsafe.output
    unrelated = CliRunner().invoke(
        build_cli(),
        ["task-disk", "baseline", "--workspace", str(repo.path), "--worktree", str(other.path)],
    )
    assert unrelated.exit_code == 1 and "Select linked worktrees" in unrelated.output


def test_workspace_cache_overlap_is_counted_only_in_the_workspace(
    tmp_path, monkeypatch, git_fixture
):
    repo = git_fixture.repository(tmp_path / "repo")
    cache = repo.path / ".cache"
    _provider(tmp_path, monkeypatch, cache)
    item = _file(cache / "blob", MIB)
    ref = _baseline(repo.path)
    _file(item, 5 * MIB)

    result = _summary(repo.path, ref)
    assert result["workspace"]["known_delta_bytes"] == 4 * MIB
    assert result["shared_caches"]["known_delta_bytes"] == 0
    assert result["scope_changes"]["overlap_count_after"] == 1


def test_shared_hardlink_is_counted_once_and_reported_as_overlap(
    tmp_path, monkeypatch, git_fixture
):
    repo = git_fixture.repository(tmp_path / "repo")
    cache = tmp_path / "global"
    cache.mkdir()
    _provider(tmp_path, monkeypatch, cache)
    ref = _baseline(repo.path)
    local_file = _file(repo.path / "output", MIB)
    (cache / "linked").hardlink_to(local_file)

    result = _summary(repo.path, ref)
    assert result["workspace"]["known_delta_bytes"] == MIB
    assert result["shared_caches"]["known_delta_bytes"] == 0
    assert result["scope_changes"]["overlap_count_after"] == 1


def test_missing_worktree_and_changed_shared_cache_are_not_reported_as_growth(
    tmp_path, monkeypatch, git_fixture
):
    repo = git_fixture.repository(tmp_path / "repo")
    linked = repo.add_worktree(tmp_path / "linked", "task")
    cache = tmp_path / "cache-before"
    _file(cache / "data", MIB)
    _provider(tmp_path, monkeypatch, cache)
    ref = _baseline(repo.path, linked.path)

    repo.git("worktree", "remove", str(linked.path))
    replacement = tmp_path / "cache-after"
    _file(replacement / "data", 9 * MIB)
    _provider(tmp_path, monkeypatch, replacement)
    result = _summary(repo.path, ref)
    assert result["worktrees"]["known_delta_bytes"] == 0
    assert result["worktrees"]["unmeasured_items"] > 0
    assert result["shared_caches"]["changes"][0]["delta_bytes"] is None
    assert result["scope_changes"]["registered_worktrees_removed"] == 1
    assert result["scope_changes"]["shared_cache_locations_changed"] == 1


def test_unreadable_output_is_unknown_and_baselines_have_separate_retention(
    tmp_path, monkeypatch, git_fixture
):
    from devdoctor import history, sizer

    repo = git_fixture.repository(tmp_path / "repo")
    _provider(tmp_path, monkeypatch, tmp_path / "shared")
    monkeypatch.setattr(history, "AUTO_SNAPSHOT_RETENTION", 2)
    blob = _file(repo.path / "dist" / "no-access", MIB)
    old_ref = _baseline(repo.path)
    ref = _baseline(repo.path)
    normal = tmp_path / "xdg" / "devdoctor" / "snapshots" / old_ref
    normal.parent.mkdir(parents=True)
    normal.write_text("user snapshot from another command")
    _baseline(repo.path)
    assert "Baseline not found" in _compare(repo.path, old_ref).output
    assert normal.read_text() == "user snapshot from another command"

    original = sizer._lstat

    def unreadable(item):
        if Path(item.path) == blob:
            raise PermissionError
        return original(item)

    monkeypatch.setattr(sizer, "_lstat", unreadable)
    result = _summary(repo.path, ref)
    assert result["workspace"]["known_delta_bytes"] == 0
    assert result["workspace"]["changes"] == [
        {"area": "dist", "delta_bytes": None, "worktree": None}
    ]
    assert result["scope_changes"]["unmeasured_roots"] == 1


def test_unavailable_shared_catalogue_keeps_non_git_workspace_comparable(
    tmp_path, monkeypatch, git_fixture
):
    workspace = tmp_path / "folder"
    glob_cache = tmp_path / "private-global"
    _provider(tmp_path, monkeypatch, glob_cache)
    _file(glob_cache / "cached", 2 * MIB)
    source = _file(workspace / "dist" / "bundle", MIB)
    ref = _baseline(workspace)
    _file(source, 3 * MIB)
    (tmp_path / "task-paths.yaml").write_text("invalid YAML for private-global: [")

    result = _summary(workspace, ref)
    assert result["workspace"]["known_delta_bytes"] == 2 * MIB
    assert result["shared_caches"]["unmeasured_items"] == 1
    assert result["shared_caches"]["changes"][0]["delta_bytes"] is None
    assert result["scope_changes"]["shared_cache_locations_changed"] == 0
