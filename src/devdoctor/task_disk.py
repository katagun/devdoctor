"""Scoped, metadata-only task disk measurements and baselines."""

from __future__ import annotations

import json
import logging
import re
import stat
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from yaml import YAMLError

from devdoctor import discovery, history, registry
from devdoctor.ports import Shell
from devdoctor.providers._git import GitRunner
from devdoctor.providers._git_queries import GitQueryError, common_git_dir, list_worktrees
from devdoctor.providers.project_artifacts import ProjectArtifactIndex
from devdoctor.sizer import FileId, size_file_from_stat, size_many
from devdoctor.types import Entry, HardlinkRecord, ScanFilters, SnapshotKind

logger = logging.getLogger(__name__)

DEFAULT_CACHE_PROVIDERS = ("npm-cache", "pip-cache", "pnpm-store", "uv-cache")
CACHE_PROVIDERS = tuple(
    sorted(
        {
            *DEFAULT_CACHE_PROVIDERS,
            "bun-cache",
            "cargo-dependency-cache",
            "go-caches",
            "gradle-caches",
            "maven-repo",
            "nuget-caches",
            "yarn-cache",
        }
    )
)
_AREAS = {
    "node_modules": "node_modules",
    ".venv": "virtual environment",
    "target": "target",
    "build": "build",
    "dist": "dist",
    ".next": ".next",
    ".cache": "project cache",
    ".tox": ".tox",
    ".nox": ".nox",
    ".terraform": ".terraform",
}
_BASELINE_NAME = re.compile(r"\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-\d{6}--manual\.json")
_SCHEMA_VERSION = 1
Group = Literal["workspace", "worktrees", "shared_caches"]


class TaskDiskError(ValueError):
    pass


@dataclass(frozen=True)
class Workspace:
    root: Path
    identity: str
    git_dir: Path | None
    registered: tuple[Path, ...]


def workspace_for(shell: Shell, directory: Path) -> Workspace:
    root = directory.resolve()
    git = GitRunner(shell)
    if not shell.which("git"):
        if (root / ".git").exists():
            raise TaskDiskError("Git is needed to identify this workspace and its worktrees.")
        return Workspace(root, _root_identity(root), None, ())
    top = git.run(root, ["rev-parse", "--show-toplevel"], extra_env={"LC_ALL": "C"})
    if not top.ok:
        # A normal non-Git directory can still be measured. A Git error other
        # than being outside a repository cannot safely define a worktree scope.
        if "not a git repository" not in top.stderr.lower():
            raise TaskDiskError("Could not identify the repository for this workspace.")
        return Workspace(root, _root_identity(root), None, ())
    root = Path(top.stdout.removesuffix("\n")).resolve()
    try:
        repo = common_git_dir(git, root).resolve()
        registered = {
            record.path.resolve() for record in list_worktrees(git, root) if not record.bare
        }
    except GitQueryError as exc:
        raise TaskDiskError("Could not list worktrees. Git 2.36 or newer is required.") from exc
    if root not in registered:
        raise TaskDiskError("Git did not list this workspace as a worktree.")
    return Workspace(root, _root_identity(root), repo, tuple(sorted(registered - {root})))


def _root_identity(path: Path) -> str:
    try:
        item = path.stat()
    except OSError as exc:
        raise TaskDiskError("The workspace directory is missing or unreadable.") from exc
    if not stat.S_ISDIR(item.st_mode):
        raise TaskDiskError("The workspace must be a directory.")
    return f"{item.st_dev}:{item.st_ino}"


@dataclass(frozen=True)
class TaskScope:
    workspace: str
    identity: str
    git_dir: str | None
    worktrees: list[str]
    shared_providers: list[str]

    @classmethod
    def create(
        cls, workspace: Workspace, worktrees: tuple[Path, ...], providers: tuple[str, ...]
    ) -> TaskScope:
        selected = {path.resolve() for path in worktrees}
        if not selected <= set(workspace.registered):
            raise TaskDiskError("Select linked worktrees of this repository using --worktree.")
        if any(not path.is_dir() for path in selected):
            raise TaskDiskError("One or more selected worktrees are missing or unreadable.")
        return cls(
            str(workspace.root),
            workspace.identity,
            str(workspace.git_dir) if workspace.git_dir else None,
            sorted(map(str, selected)),
            sorted(set(providers)),
        )

    def check_workspace(self, workspace: Workspace) -> None:
        actual = (
            str(workspace.root),
            workspace.identity,
            str(workspace.git_dir) if workspace.git_dir else None,
        )
        if actual != (self.workspace, self.identity, self.git_dir):
            raise TaskDiskError(
                "This baseline belongs to a different workspace. Capture a new baseline."
            )


@dataclass(frozen=True)
class Measurement:
    group: Group
    root: str
    name: str
    area: str
    bytes: int | None

    @property
    def key(self) -> tuple[Group, str, str]:
        return self.group, self.root, self.name


@dataclass(frozen=True)
class TaskReading:
    scanned_at: str
    registered_worktrees: list[str]
    root_identities: dict[str, str]
    incomplete_roots: list[str]
    cache_paths: dict[str, list[str]]
    rows: list[Measurement]
    overlaps: int


@dataclass(frozen=True)
class TaskBaseline:
    scope: TaskScope
    reading: TaskReading

    def save(self, directory: Path) -> str:
        body = json.dumps({"schema_version": _SCHEMA_VERSION, **asdict(self)})
        path = history.write_snapshot_payload(
            body,
            datetime.fromisoformat(self.reading.scanned_at),
            SnapshotKind.MANUAL,
            directory,
        )
        history.prune_snapshots(directory, SnapshotKind.MANUAL, history.AUTO_SNAPSHOT_RETENTION)
        return path.name

    @classmethod
    def load(cls, directory: Path, name: str) -> TaskBaseline:
        if not _BASELINE_NAME.fullmatch(name):
            raise TaskDiskError("Use the baseline ID printed by devdoctor task-disk baseline.")
        try:
            data = json.loads((directory / name).read_text())
            if data["schema_version"] != _SCHEMA_VERSION:
                raise ValueError("unsupported baseline schema")
            reading = data["reading"]
            reading["rows"] = [Measurement(**row) for row in reading["rows"]]
            return cls(TaskScope(**data["scope"]), TaskReading(**reading))
        except FileNotFoundError as exc:
            raise TaskDiskError("Baseline not found. Capture a new task-disk baseline.") from exc
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise TaskDiskError("Baseline could not be read. Capture a new one.") from exc


def _file_id(path: Path) -> FileId | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    return info.st_dev, info.st_ino


def _ids(paths: Iterable[Path]) -> frozenset[FileId]:
    return frozenset(identity for path in paths if (identity := _file_id(path)) is not None)


class _Allocations:
    def __init__(self) -> None:
        self._seen: set[FileId] = set()
        self.overlaps = 0

    def claim(self, size: int, hardlinks: tuple[HardlinkRecord, ...]) -> int:
        for record in hardlinks:
            if record.key in self._seen:
                size -= record.allocated_bytes
                self.overlaps += 1
            self._seen.add(record.key)
        return max(0, size)


def _workspace_rows(
    root: Path, group: Group, exclusions: frozenset[FileId], allocations: _Allocations
) -> tuple[list[Measurement], bool]:
    index = ProjectArtifactIndex((root,), exclude=exclusions)
    git_locations = index.git_candidates()
    nested_checkouts = {
        path
        for path in (
            *git_locations.repositories,
            *(pointer.path for pointer in git_locations.pointers),
        )
        if path != root
    }
    exclusions |= _ids(nested_checkouts)
    try:
        children = sorted(root.iterdir())
        root_device = root.stat().st_dev
    except OSError:
        return [], True
    artifacts = tuple(
        path
        for path in index.artifact_paths()
        if (identity := _file_id(path)) is not None
        and identity[0] == root_device
        and not any(path.is_relative_to(checkout) for checkout in nested_checkouts)
    )
    roots: set[Path] = set(artifacts)
    direct_bytes = 0
    partial = False
    for child in children:
        try:
            item = child.lstat()
        except OSError:
            partial = True
            continue
        if item.st_dev != root_device or (item.st_dev, item.st_ino) in exclusions:
            continue
        if stat.S_ISDIR(item.st_mode):
            roots.add(child)
        elif stat.S_ISREG(item.st_mode):
            result = size_file_from_stat(child, item)
            direct_bytes += allocations.claim(result.allocated_bytes, result.hardlinks)
    targets = sorted(roots)
    results = size_many(targets, exclude=exclusions | _ids(artifacts))
    root_name = str(root)
    rows = [Measurement(group, root_name, ".", "workspace files", direct_bytes)]
    for target, result in zip(targets, results, strict=True):
        if result.skipped_paths:
            partial = True
        size = (
            allocations.claim(result.allocated_bytes, result.hardlinks)
            if not result.skipped_paths
            else None
        )
        rows.append(
            Measurement(
                group,
                root_name,
                str(target.relative_to(root)),
                _AREAS.get(target.name, "directory"),
                size,
            )
        )
    return rows, partial


def _collect_shared(
    shell: Shell, names: list[str], workspace_paths: tuple[Path, ...], allocations: _Allocations
) -> tuple[list[Measurement], dict[str, list[str]], int]:
    try:
        providers = registry.load_providers(shell)
        report = discovery.scan(
            providers, ScanFilters(providers=frozenset(names)), datetime.now(UTC)
        )
    except (OSError, ValueError, YAMLError):
        logger.debug("Could not read the shared cache catalogue", exc_info=True)
        return [Measurement("shared_caches", "", name, name, None) for name in names], {}, 0
    available = {timing.name for timing in report.per_provider}
    # A diagnostic from a measured provider can mean its footprint is partial.
    # Do not turn that partial footprint into growth or a disappearance.
    incomplete = {
        name for name in names if any(note.startswith(f"{name}:") for note in report.diagnostics)
    }
    by_provider = report.by_provider()
    measured: dict[str, list[tuple[Path, Entry]]] = {name: [] for name in names}
    footprints = [
        (entry.path.resolve(), entry)
        for entry in report.entries
        if entry.path is not None
        and entry.footprint_bytes is not None
        and entry.provider not in incomplete
    ]
    accepted_roots: set[Path] = set()
    overlaps = 0
    for path, entry in sorted(
        footprints, key=lambda row: (len(row[0].parts), row[0], row[1].provider)
    ):
        if any(path.is_relative_to(root) or root.is_relative_to(path) for root in workspace_paths):
            overlaps += 1
            continue
        if any(path.is_relative_to(root) for root in accepted_roots):
            overlaps += 1
            continue
        measured[entry.provider].append((path, entry))
        accepted_roots.add(path)
    rows = []
    locations = {}
    for name in names:
        entries = measured[name]
        size = None
        if (
            name in available
            and name not in incomplete
            and all(
                entry.path is not None and entry.footprint_bytes is not None
                for entry in by_provider.get(name, [])
            )
        ):
            size = sum(
                allocations.claim(entry.footprint_bytes or 0, entry.hardlinks)
                for _, entry in entries
            )
            locations[name] = sorted(str(path) for path, _ in entries)
        rows.append(Measurement("shared_caches", "", name, name, size))
    return rows, locations, overlaps


def measure(
    shell: Shell,
    workspace: Workspace,
    scope: TaskScope,
    state_directory: Path,
) -> TaskReading:
    scope.check_workspace(workspace)
    registered = (workspace.root, *workspace.registered)
    excluded_paths = [
        *registered,
        *(path / ".git" for path in registered),
        state_directory,
        state_directory / "task-snapshots",
    ]
    if workspace.git_dir:
        excluded_paths.append(workspace.git_dir)
    exclusions = _ids(excluded_paths)
    allocations = _Allocations()
    rows = []
    root_identities = {}
    incomplete_roots = []
    for index, path in enumerate((workspace.root, *map(Path, scope.worktrees))):
        group: Group = "workspace" if index == 0 else "worktrees"
        if path not in registered or not path.is_dir():
            incomplete_roots.append(str(path))
            continue
        root_identities[str(path)] = _root_identity(path)
        found, partial = _workspace_rows(path, group, exclusions, allocations)
        rows.extend(found)
        if partial:
            incomplete_roots.append(str(path))
    caches, locations, overlaps = _collect_shared(
        shell, scope.shared_providers, registered, allocations
    )
    rows.extend(caches)
    return TaskReading(
        datetime.now(UTC).isoformat(),
        list(map(str, workspace.registered)),
        root_identities,
        incomplete_roots,
        locations,
        rows,
        overlaps + allocations.overlaps,
    )


@dataclass(frozen=True)
class Change:
    measurement: Measurement
    before_bytes: int | None
    after_bytes: int | None

    @property
    def delta_bytes(self) -> int | None:
        if self.before_bytes is None or self.after_bytes is None:
            return None
        return self.after_bytes - self.before_bytes


def compare(before: TaskReading, after: TaskReading) -> list[Change]:
    old = {row.key: row for row in before.rows}
    new = {row.key: row for row in after.rows}
    changes = []
    for key in sorted(old.keys() | new.keys()):
        left, right = old.get(key), new.get(key)
        row = new[key] if right is not None else old[key]
        before_bytes = _value(left, row, before)
        after_bytes = _value(right, row, after)
        if row.group == "shared_caches":
            old_roots = set(before.cache_paths.get(row.name, ()))
            new_roots = set(after.cache_paths.get(row.name, ()))
            if old_roots and new_roots and old_roots.isdisjoint(new_roots):
                # The provider now points to different storage. Keep the measured
                # endpoints out of the delta rather than reporting false growth.
                after_bytes = None
        elif before.root_identities.get(row.root) != after.root_identities.get(row.root):
            after_bytes = None
        changes.append(Change(row, before_bytes, after_bytes))
    return changes


def _value(row: Measurement | None, reference: Measurement, reading: TaskReading) -> int | None:
    if row is not None:
        return row.bytes
    if reference.root in reading.incomplete_roots:
        return None
    return 0


COMPARISON_NOTE = (
    "These changes were observed during the interval. Other processes and worktrees can contribute."
)
GROUPS: tuple[Group, ...] = ("workspace", "worktrees", "shared_caches")
SUMMARY_LIMIT = 8


def changed_rows(changes: list[Change]) -> list[Change]:
    return sorted(
        (change for change in changes if change.delta_bytes != 0),
        key=lambda change: (change.delta_bytes is None, -abs(change.delta_bytes or 0)),
    )


def scope_changes(before: TaskReading, after: TaskReading) -> dict[str, int]:
    old = set(before.registered_worktrees)
    new = set(after.registered_worktrees)
    return {
        "registered_worktrees_added": len(new - old),
        "registered_worktrees_removed": len(old - new),
        "shared_cache_locations_changed": sum(
            before.cache_paths[name] != paths
            for name, paths in after.cache_paths.items()
            if name in before.cache_paths
        ),
        "unmeasured_roots": len(set(before.incomplete_roots) | set(after.incomplete_roots)),
        "overlap_count_before": before.overlaps,
        "overlap_count_after": after.overlaps,
    }


def summary(
    baseline_id: str, baseline: TaskBaseline, after: TaskReading, changes: list[Change]
) -> dict[str, object]:
    before = baseline.reading
    result: dict[str, object] = {
        "schema_version": _SCHEMA_VERSION,
        "baseline": baseline_id,
        "before": before.scanned_at,
        "after": after.scanned_at,
        "note": COMPARISON_NOTE,
        "included_worktrees": len(baseline.scope.worktrees),
        "scope_changes": scope_changes(before, after),
    }
    worktree_number = {root: idx for idx, root in enumerate(baseline.scope.worktrees, 1)}
    for group in GROUPS:
        group_rows = [change for change in changes if change.measurement.group == group]
        ranked = changed_rows(group_rows)
        measured = [change.delta_bytes for change in group_rows if change.delta_bytes is not None]
        unmeasured = len(group_rows) - len(measured)
        detail = [
            {
                "area": change.measurement.area,
                "worktree": worktree_number.get(change.measurement.root),
                "delta_bytes": change.delta_bytes,
            }
            for change in ranked[:SUMMARY_LIMIT]
        ]
        result[group] = {
            "known_delta_bytes": sum(delta for delta in measured if delta is not None),
            "unmeasured_items": unmeasured,
            "changes": detail,
            "omitted_changes": max(0, len(ranked) - SUMMARY_LIMIT),
        }
    return result


def capture(
    shell: Shell,
    workspace: Path,
    state_directory: Path,
    worktrees: tuple[Path, ...],
    providers: tuple[str, ...],
) -> str:
    directory = state_directory / "task-snapshots"
    current = workspace_for(shell, workspace)
    scope = TaskScope.create(current, worktrees, providers or DEFAULT_CACHE_PROVIDERS)
    reading = measure(shell, current, scope, state_directory)
    return TaskBaseline(scope, reading).save(directory)


def reread(
    shell: Shell, workspace: Path, state_directory: Path, baseline_id: str
) -> tuple[TaskBaseline, TaskReading]:
    earlier = TaskBaseline.load(state_directory / "task-snapshots", baseline_id)
    current = workspace_for(shell, workspace)
    after = measure(shell, current, earlier.scope, state_directory)
    return earlier, after
