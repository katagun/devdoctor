"""Linked git worktrees, reclaimable once integrated into the default branch and clean.

Spec: docs/superpowers/specs/2026-09-12-git-worktree-provider-design.md
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from devdoctor.ports import Shell
from devdoctor.providers._git import (
    GitRunner,
    WorktreeRecord,
    read_worktree_pointer,
    supports_merge_tree_write_tree,
    supports_worktree_list_z,
)
from devdoctor.providers._git_queries import (
    DefaultBranch,
    GitQueryError,
    MergeTreeContext,
    check_integration,
    common_git_dir,
    has_ignored_data,
    head_commit_times,
    is_partial_clone,
    list_worktrees,
    resolve_default_branch,
    worktree_belongs_to,
    worktree_status,
)
from devdoctor.providers._worktree_nesting import check_nesting
from devdoctor.providers._worktree_states import (
    WorktreeFacts,
    WorktreeState,
    advice_message,
    classify,
    worktree_label,
)
from devdoctor.providers.base import Provider, _stat_kwargs
from devdoctor.providers.project_artifacts import GitCandidates, ProjectArtifactIndex
from devdoctor.sizer import size_path_detailed
from devdoctor.types import (
    AdviceAction,
    CommandAction,
    DiskUsage,
    Entry,
    Refusal,
    RefusalKind,
    Risk,
    render_cleanup_action,
)

# Every check is an independent subprocess, so worktrees classify in parallel (spec §4.2).
WORKER_THREADS = 4


@dataclass(frozen=True)
class _Repository:
    """Facts computed once per repository (spec §4.2 step 3)."""

    path: Path
    # The failure, when git could not name the repository's common git directory.
    common_dir: Path | GitQueryError
    default: DefaultBranch | None
    merge_tree: MergeTreeContext | None
    # None when the batched `git log` failed.
    head_times: dict[str, float] | None


class GitWorktreeProvider(Provider):
    name = "git-worktrees"
    family = "vcs"
    description = "Linked git worktrees already integrated into the default branch"
    platforms = ("darwin", "linux")
    risk = Risk.RECLAIMABLE
    required_binary = "git"
    details = (
        "Lists the linked worktrees of repositories found under the project roots. A clean "
        "integrated worktree is removable unless it contains a nested repository or "
        "ignored data outside recognized dependency and cache directories."
    )

    def __init__(self, shell: Shell, *, index: ProjectArtifactIndex | None = None) -> None:
        super().__init__(shell)
        self._index = index or ProjectArtifactIndex()
        self._git = GitRunner(shell)

    def discover(self) -> list[Entry]:
        return self._run(None)

    def discover_selected(self, ids: frozenset[str]) -> list[Entry]:
        if not ids:
            return []
        return self._run(ids)

    def _run(self, wanted: frozenset[str] | None) -> list[Entry]:
        version = self._git.version()
        if version is None:
            self.diagnostics.append(
                "git-worktrees: could not determine the git version; no worktrees reported"
            )
            return []
        if not supports_worktree_list_z(version):
            found = ".".join(map(str, version))
            self.diagnostics.append(
                f"git-worktrees: worktree listing needs git 2.36, found git {found}; "
                "no worktrees reported"
            )
            return []
        objects_dir = (
            self._create_objects_dir() if supports_merge_tree_write_tree(version) else None
        )
        try:
            return self._discover(self._index.git_candidates(), objects_dir, wanted)
        finally:
            if objects_dir is not None:
                self._remove_objects_dir(objects_dir)

    def _discover(
        self,
        candidates: GitCandidates,
        objects_dir: Path | None,
        wanted: frozenset[str] | None = None,
    ) -> list[Entry]:
        listed: set[str] = set()
        failed: set[str] = set()
        work: list[tuple[_Repository, WorktreeRecord]] = []
        for repository in _repositories(candidates):
            try:
                records = list_worktrees(self._git, repository)
            except GitQueryError as exc:
                failed.add(_real(repository))
                self.diagnostics.append(
                    f"git-worktrees: git worktree list failed for {repository}: {exc}"
                )
                continue
            listed.update(_real(record.path) for record in records)
            linked = self._linked_worktrees(repository, records)
            # Every repository is still listed above: whether a worktree may be
            # removed depends on what all of them register.
            chosen = linked if wanted is None else [r for r in linked if str(r.path) in wanted]
            if chosen:
                facts = self._repository_facts(repository, linked, objects_dir)
                work.extend((facts, record) for record in chosen)
        # Every repository has been listed: a worktree holding any of them is not removable.
        registered = frozenset(listed)
        with ThreadPoolExecutor(max_workers=WORKER_THREADS) as pool:
            entries = list(
                pool.map(lambda item: self._worktree_entry(item[0], item[1], registered), work)
            )
        unverifiable = self._unverifiable_entries(candidates, listed, failed)
        if wanted is not None:
            unverifiable = [entry for entry in unverifiable if entry.id in wanted]
        entries.extend(unverifiable)
        return entries

    def _linked_worktrees(
        self, repository: Path, records: list[WorktreeRecord]
    ) -> list[WorktreeRecord]:
        """Drop states 1 and 2 (spec §5.1): the primary, bare, prunable and missing."""
        linked: list[WorktreeRecord] = []
        stale = 0
        for record in records[1:]:
            if record.bare:
                continue
            try:
                is_dir = stat.S_ISDIR(record.path.stat().st_mode)
            except (FileNotFoundError, NotADirectoryError):
                is_dir = False
            except OSError as exc:
                self.diagnostics.append(
                    f"git-worktrees: could not access registered worktree {record.path} "
                    f"({exc.strerror}); not reported"
                )
                continue
            if record.prunable or not is_dir:
                stale += 1
                continue
            linked.append(record)
        if stale:
            self.diagnostics.append(
                f"git-worktrees: {stale} registered worktree(s) of {repository} are missing "
                f'or no longer valid; run "git -C {repository} worktree prune"'
            )
        return linked

    def _repository_facts(
        self, repository: Path, linked: list[WorktreeRecord], objects_dir: Path | None
    ) -> _Repository:
        common_dir: Path | GitQueryError
        try:
            common_dir = common_git_dir(self._git, repository)
        except GitQueryError as exc:
            common_dir = exc  # every worktree of this repository becomes a git error
        default = resolve_default_branch(self._git, repository)
        merge_tree: MergeTreeContext | None = None
        if (
            isinstance(common_dir, Path)
            and default is not None
            and objects_dir is not None
            and not is_partial_clone(self._git, repository)
        ):
            merge_tree = MergeTreeContext(objects_dir, common_dir)
        head_times: dict[str, float] | None
        try:
            head_times = head_commit_times(
                self._git, repository, [record.head for record in linked if record.head]
            )
        except GitQueryError as exc:
            head_times = None
            self.diagnostics.append(
                f"git-worktrees: could not read HEAD commit times for {repository}: {exc}"
            )
        return _Repository(repository, common_dir, default, merge_tree, head_times)

    def _classify(
        self, repository: _Repository, record: WorktreeRecord, registered: frozenset[str]
    ) -> tuple[WorktreeState, WorktreeFacts]:
        """Gather facts in spec §5.1 order until one state matches."""
        default = repository.default
        ownership_ok, failure = self._ownership(repository, record)
        facts = WorktreeFacts(
            ownership_ok=ownership_ok,
            locked=record.locked,
            default_branch=default.name if default else None,
            failure=failure,
        )
        state = classify(facts)
        if state is not None or default is None:
            return _settled(state), facts
        try:
            if record.head is None:
                raise GitQueryError("HEAD is unknown")
            integration = check_integration(
                self._git,
                repository.path,
                default=default,
                head=record.head,
                merge_tree=repository.merge_tree,
            )
            facts = replace(facts, integration=integration)
            state = classify(facts)
            if state is None:
                facts = replace(facts, status=worktree_status(self._git, record.path))
                state = classify(facts)
            if state is None:
                nesting = check_nesting(record.path, registered)
                facts = replace(
                    facts,
                    nesting=nesting,
                    ignored_data=has_ignored_data(self._git, record.path)
                    if nesting.found_nothing
                    else None,
                )
                state = classify(facts)
        except GitQueryError as exc:
            facts = replace(facts, failure=str(exc))
            state = classify(facts)
        return _settled(state), facts

    def _ownership(
        self, repository: _Repository, record: WorktreeRecord
    ) -> tuple[bool, str | None]:
        """Whether the directory still belongs to this repository, or why git cannot tell."""
        if isinstance(repository.common_dir, GitQueryError):
            return False, str(repository.common_dir)
        try:
            return worktree_belongs_to(self._git, record.path, repository.common_dir), None
        except GitQueryError as exc:
            return False, str(exc)

    def _worktree_entry(
        self, repository: _Repository, record: WorktreeRecord, registered: frozenset[str]
    ) -> Entry:
        state, facts = self._classify(repository, record, registered)
        label = worktree_label(
            repository_name=repository.path.name,
            directory=record.path,
            state=state,
            branch=record.branch,
            head=record.head,
            detached=record.detached,
        )
        mtime = None
        if repository.head_times is not None and record.head:
            mtime = repository.head_times.get(record.head)
        if state is WorktreeState.INTEGRATED:
            return self._reclaimable_entry(repository.path, record.path, label, mtime)
        gitdir = None
        if state is WorktreeState.BROKEN_POINTER:
            # Only a pointer to a missing git directory names it in the advice (spec §5.2).
            pointer = read_worktree_pointer(record.path)
            gitdir = pointer.gitdir if pointer is not None and pointer.broken else None
        message = advice_message(
            state,
            repository=repository.path,
            gitdir=gitdir,
            lock_reason=record.lock_reason,
            default_branch=facts.default_branch,
            failure=facts.failure,
            status=facts.status,
            nesting=facts.nesting,
        )
        return self._advice_entry(record.path, label, mtime, message)

    def _unverifiable_entries(
        self, candidates: GitCandidates, listed: set[str], failed: set[str]
    ) -> list[Entry]:
        """Worktree-folder children and pointers no repository lists (spec §4.2 step 5)."""
        owners: dict[str, tuple[Path, Path]] = {}
        for pointer in candidates.pointers:
            owners.setdefault(_real(pointer.path), (pointer.path, pointer.repository))
        for child in candidates.folder_children:
            owners.setdefault(_real(child), (child, _folder_owner(child)))
        entries: list[Entry] = []
        for key, (directory, owner) in owners.items():
            # A repository whose listing failed has already been reported as a diagnostic.
            if key in listed or key in failed or _real(owner) in failed:
                continue
            try:
                mtime: float | None = directory.lstat().st_mtime
            except OSError:
                mtime = None
            label = worktree_label(
                repository_name=owner.name,
                directory=directory,
                state=WorktreeState.UNVERIFIABLE,
            )
            message = advice_message(WorktreeState.UNVERIFIABLE, repository=owner)
            entries.append(self._advice_entry(directory, label, mtime, message))
        return entries

    def _reclaimable_entry(
        self, repository: Path, path: Path, label: str, mtime: float | None
    ) -> Entry:
        # Never --force: git re-checks the worktree when the cleanup runs (spec §5.3).
        action = CommandAction(("git", "-C", str(repository), "worktree", "remove", str(path)))
        sizing = size_path_detailed(path)
        self._note_skipped(list(sizing.skipped_paths))
        size = sizing.allocated_bytes
        return Entry(
            provider=self.name,
            id=str(path),
            path=path,
            label=label,
            size_bytes=size,
            mtime=mtime,
            risk=Risk.RECLAIMABLE,
            recipe=[render_cleanup_action(action)],
            usage=DiskUsage(size, size),
            actions=(action,),
            hardlinks=sizing.hardlinks,
            **_stat_kwargs(path),
        )

    def _advice_entry(self, path: Path, label: str, mtime: float | None, message: str) -> Entry:
        # Advice entries are never sized (spec §5.2).
        return Entry(
            provider=self.name,
            id=str(path),
            path=path,
            label=label,
            size_bytes=0,
            mtime=mtime,
            risk=Risk.DANGEROUS,
            recipe=[],
            usage=DiskUsage(None, None),
            actions=(AdviceAction(message),),
            **_stat_kwargs(path),
        )

    def verify_removable(self, entry: Entry) -> Refusal | None:
        """Re-classify ``entry`` against current state, immediately before removal (#110).

        Returns None only if the worktree is still integrated and clean. Otherwise a
        ``Refusal``: ``CHANGED`` when the worktree is no longer what the scan offered,
        ``UNVERIFIED`` when it could not be re-checked (#114). Never raises: a verifier
        must answer, and every failure refuses the removal.
        """
        try:
            return self._verify_removable(entry)
        except Exception as exc:
            return Refusal(RefusalKind.UNVERIFIED, str(exc))

    # One return per refusal keeps the checks in design spec §3.3's step order.
    def _verify_removable(self, entry: Entry) -> Refusal | None:  # noqa: PLR0911
        target = _removal_target(entry)
        if target is None:
            return Refusal(RefusalKind.UNVERIFIED, "unexpected cleanup action")
        repository, path = target
        version, version_error = self._verified_version()
        if version_error is not None:
            return Refusal(RefusalKind.UNVERIFIED, version_error)
        try:
            records = list_worktrees(self._git, repository)
        except GitQueryError as exc:
            return Refusal(RefusalKind.UNVERIFIED, f"git worktree list failed: {exc}")
        real = _real(path)
        inaccessible = _inaccessible(records, real)
        if inaccessible is not None:
            return Refusal(RefusalKind.UNVERIFIED, inaccessible)
        record = next(
            (r for r in self._linked_worktrees(repository, records) if _real(r.path) == real),
            None,
        )
        if record is None:
            return Refusal(RefusalKind.CHANGED, "no longer registered")
        registered = frozenset(_real(r.path) for r in records)
        objects_dir = (
            self._create_objects_dir() if supports_merge_tree_write_tree(version) else None
        )
        try:
            facts = self._repository_facts(repository, [], objects_dir)
            state, _ = self._classify(facts, record, registered)
        finally:
            if objects_dir is not None:
                self._remove_objects_dir(objects_dir)
        if state is WorktreeState.GIT_ERROR:
            return Refusal(RefusalKind.UNVERIFIED, state.value)
        if state is not WorktreeState.INTEGRATED:
            return Refusal(RefusalKind.CHANGED, state.value)
        return self._changed_during_verification(repository, real, record.head)

    def _changed_during_verification(
        self, repository: Path, real: str, head: str | None
    ) -> Refusal | None:
        """Catch a commit, lock, or prune landing between classifying and this final read.

        Re-lists the repository (every record, not only linked ones, so a worktree that
        just became prunable or locked is still seen) and refuses unless the same
        worktree is still there with the same HEAD it had when classification began.
        """
        changed = Refusal(RefusalKind.CHANGED, "changed during verification")
        try:
            records = list_worktrees(self._git, repository)
        except GitQueryError:
            return changed
        record = next((r for r in records if _real(r.path) == real), None)
        if record is None or record.head != head or record.locked or record.prunable:
            return changed
        return None

    def _verified_version(self) -> tuple[tuple[int, int, int] | None, str | None]:
        """The installed git version, or why verification cannot use it."""
        version = self._git.version()
        if version is None:
            return None, "git version unknown"
        if not supports_worktree_list_z(version):
            found = ".".join(map(str, version))
            return None, f"git {found} is older than 2.36"
        return version, None

    def _create_objects_dir(self) -> Path | None:
        try:
            return Path(tempfile.mkdtemp(prefix="devdoctor-merge-tree-"))
        except OSError as exc:
            self.diagnostics.append(
                f"git-worktrees: could not create a temporary object directory ({exc}); "
                "checking integration with merge-base --is-ancestor"
            )
            return None

    def _remove_objects_dir(self, path: Path) -> None:
        try:
            shutil.rmtree(path)
        except OSError as exc:
            self.diagnostics.append(
                f"git-worktrees: could not remove temporary object directory {path}: {exc}"
            )


def _inaccessible(records: list[WorktreeRecord], real: str) -> str | None:
    """Why a still-registered worktree directory cannot be read, if it cannot (#114).

    ``_linked_worktrees`` drops such a worktree with only a diagnostic, which would read
    as "no longer registered"; this names the real reason. Prunable records are checked
    too, on purpose: git marks an unreadable worktree prunable because its own stat fails.
    """
    for record in records[1:]:
        if record.bare or _real(record.path) != real:
            continue
        try:
            record.path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as exc:
            return f"cannot access {record.path}: {exc.strerror or exc}"
    return None


def _removal_target(entry: Entry) -> tuple[Path, Path] | None:
    """The repository and worktree of an entry this provider offered for removal, or None.

    Both paths must be absolute: a relative ``-C`` or worktree path would be resolved
    against the verifying process's current directory instead of the one the scan meant.
    """
    if entry.path is None or len(entry.actions) != 1:
        return None
    [action] = entry.actions
    if not isinstance(action, CommandAction):
        return None
    match action.argv:
        case ("git", "-C", repository, "worktree", "remove", path) if path == str(entry.path):
            repo_path = Path(repository)
            if not repo_path.is_absolute() or not entry.path.is_absolute():
                return None
            return repo_path, entry.path
    return None


def _repositories(candidates: GitCandidates) -> list[Path]:
    """Distinct repositories: roots the walk found, and those named by intact pointers."""
    seen: set[str] = set()
    repositories: list[Path] = []
    named = (pointer.repository for pointer in candidates.pointers if not pointer.broken)
    for path in (*candidates.repositories, *named):
        key = _real(path)
        if key not in seen:
            seen.add(key)
            repositories.append(path)
    return repositories


def _folder_owner(child: Path) -> Path:
    """The project owning a worktree folder: the parent of ``.worktrees`` or ``.claude``."""
    folder = child.parent
    return folder.parent.parent if folder.name == "worktrees" else folder.parent


def _real(path: Path) -> str:
    return os.path.realpath(path)


def _settled(state: WorktreeState | None) -> WorktreeState:
    if state is None:
        raise AssertionError("classification finished without a state")
    return state
