"""Exercise incomplete project metadata and worktree verification failures."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from devdoctor.providers import (
    _git as git,
)
from devdoctor.providers import (
    _git_queries as queries,
)
from devdoctor.providers import (
    _worktree_nesting as nesting,
)
from devdoctor.providers import (
    _worktree_states as states,
)
from devdoctor.providers import (
    base,
)
from devdoctor.providers import (
    git_worktrees as trees,
)
from devdoctor.providers import (
    project_artifacts as projects,
)
from tests.conftest import FakeShell


def test_incomplete_git_output(tmp_path, monkeypatch):
    assert git.parse_worktree_porcelain(f"worktree {tmp_path}")[0].path == tmp_path
    assert git.parse_status_porcelain("\n").is_clean
    assert git._c_quote("\x01") == '"\\001"'
    runner = Mock()
    failure = git.GitResult(1, "", "\n message", False, 1)
    assert failure.failure_summary() == "message"
    runner.run.return_value = failure
    head = "a" * 40
    monkeypatch.setattr(queries, "_peel", lambda *_: head)
    monkeypatch.setattr(queries, "_rev_parse", lambda *_: None)
    assert queries.resolve_default_branch(runner, tmp_path) is None
    runner.run.return_value = git.GitResult(0, "extensions.partialclone \n", "", False, 1)
    assert not queries.is_partial_clone(runner, tmp_path)
    runner.run.return_value = git.GitResult(0, f"{head} unknown\n", "", False, 1)
    assert queries.head_commit_times(runner, tmp_path, [head]) == {}
    backlink = tmp_path / "gitdir"
    backlink.touch()
    monkeypatch.setattr(queries.os, "read", Mock(side_effect=OSError))
    assert queries._read_backlink(backlink) is None


def test_unreadable_nesting(tmp_path, monkeypatch):
    path = tmp_path / "file"
    path.touch()
    assert nesting.check_deletion_root(path).found_nothing
    (tmp_path / ".git").mkdir()
    assert nesting._walk(str(tmp_path)).found_nothing
    assert nesting._looks_like_repository(str(tmp_path), ["objects", "refs"], ["HEAD"])

    def walk(root, onerror):
        onerror(PermissionError(13, "denied", str(path)))
        yield root, [], []

    monkeypatch.setattr(nesting.os, "walk", walk)
    assert nesting._walk(str(tmp_path)).unreadable == "file"
    with monkeypatch.context() as patch:
        patch.setattr(type(path), "lstat", Mock(side_effect=PermissionError))
        result = nesting.check_deletion_root(path)
    assert result.unreadable == "."


def test_incomplete_verification(tmp_path, monkeypatch):
    facts = states.WorktreeFacts(
        True,
        False,
        "main",
        integration=states.Integration.INTEGRATED,
        status=git.StatusCounts(0, 0),
        nesting=states.NestedCheck(),
    )
    assert states.classify(facts) is None
    with pytest.raises(AssertionError):
        trees._settled(None)
    tree = trees.GitWorktreeProvider(FakeShell())
    record = git.WorktreeRecord(tmp_path, None, None)
    records = [record, replace(record, bare=True)]
    assert not tree._linked_worktrees(tmp_path, records)
    assert trees._inaccessible(records, str(tmp_path)) is None
    monkeypatch.setattr(tree, "_ownership", lambda *_: (True, None))
    state, _ = tree._classify(
        SimpleNamespace(default=SimpleNamespace(name="main")), record, frozenset()
    )
    assert state is states.WorktreeState.GIT_ERROR
    [advice] = tree._unverifiable_entries(
        projects.GitCandidates((), (), (tmp_path / "gone",)), set(), set()
    )
    assert trees._removal_target(advice) is None
    assert trees._removal_target(replace(advice, actions=())) is None
    monkeypatch.setattr(trees, "list_worktrees", Mock(side_effect=trees.GitQueryError))
    assert tree._changed_during_verification(tmp_path, str(tmp_path), None) is not None
    child = tmp_path / "child"
    child.mkdir()
    entry = tree._reclaimable_entry(tmp_path, child, "test", None)
    monkeypatch.setattr(tree, "_verified_version", lambda: ((2, 37, 0), None))
    monkeypatch.setattr(trees, "list_worktrees", lambda *_: [record, replace(record, path=child)])
    monkeypatch.setattr(tree, "_repository_facts", lambda *_: None)
    monkeypatch.setattr(tree, "_classify", lambda *_: (state, None))
    assert tree.verify_removable(entry).kind is trees.RefusalKind.UNVERIFIED


def test_malformed_path_recipes(tmp_path):
    assert not base._stat_kwargs(tmp_path / "gone")
    with pytest.raises(ValueError, match="missing"):
        base.PathProvider.from_yaml({}, FakeShell())
    with pytest.raises(ValueError, match="recipe"):
        base.PathProvider.from_yaml(
            dict(name="test", risk="safe", platforms=[], paths=[], recipe=3), FakeShell()
        )
    bad, advice, command = base._typed_path_actions(["'", " ", "echo hi", "tool arg"], tmp_path)
    assert isinstance(bad, base.AdviceAction)
    assert advice == base.AdviceAction("hi")
    assert command == base.CommandAction(("tool", "arg"))


def test_project_exclusions_and_empty_candidates(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", f"{tmp_path}:{tmp_path}")
    assert projects._roots() == [tmp_path]
    assert not projects._walkable_child(tmp_path, "gone", frozenset(), 1, frozenset())
    assert not projects._children(tmp_path / "gone")
    (tmp_path / "package.json").touch()
    node = tmp_path / "node_modules"
    node.mkdir()
    info = node.stat()
    index = projects._index_projects((tmp_path,), frozenset({(info.st_dev, info.st_ino)}))
    assert not any(index.matches.values())
    assert not projects.NodeModulesProvider(FakeShell()).discover()
