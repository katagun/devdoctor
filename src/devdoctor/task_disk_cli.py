"""CLI for explicit task disk baselines and comparisons."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import click

from devdoctor import task_disk as disk
from devdoctor.config import load_app_settings
from devdoctor.ports import Shell
from devdoctor.units import human_bytes

_GROUP_LABELS: dict[disk.Group, str] = {
    "workspace": "Workspace",
    "worktrees": "Included worktrees",
    "shared_caches": "Shared caches",
}


@click.group("task-disk")
@click.pass_context
def task_disk(ctx: click.Context) -> None:
    """Measure disk usage before and after a task."""
    if not ctx.find_root().params.get("verbose"):
        # Provider logs can contain absolute paths. The report carries partial
        # results without repeating those diagnostics. Explicit -v still works.
        logger = logging.getLogger("devdoctor")
        level = logger.level
        logger.setLevel(logging.CRITICAL + 1)
        ctx.call_on_close(lambda: logger.setLevel(level))


_WORKSPACE = click.option(
    "--workspace",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=".",
    help="Workspace directory (defaults to the current directory).",
)


@task_disk.command()
@_WORKSPACE
@click.option(
    "--worktree",
    "worktrees",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    multiple=True,
    help="Include a linked worktree. Repeat to include more.",
)
@click.option(
    "--shared-provider",
    "providers",
    type=click.Choice(disk.CACHE_PROVIDERS),
    multiple=True,
    help="Choose monitored shared caches. Defaults to npm, pip, pnpm and uv.",
)
@click.pass_context
def baseline(
    ctx: click.Context, workspace: Path, worktrees: tuple[Path, ...], providers: tuple[str, ...]
) -> None:
    """Capture a local baseline and print its ID."""
    shell: Shell = ctx.obj["shell"]
    state_directory = load_app_settings().data_dir
    directory = state_directory / "task-snapshots"
    try:
        current = disk.workspace_for(shell, workspace)
        scope = disk.TaskScope.create(current, worktrees, providers or disk.DEFAULT_CACHE_PROVIDERS)
        reading = disk.measure(shell, current, scope, state_directory)
        baseline_id = disk.TaskBaseline(scope, reading).save(directory)
    except disk.TaskDiskError as exc:
        raise click.ClickException(str(exc)) from exc
    except OSError as exc:
        raise click.ClickException("Could not measure the workspace or save the baseline.") from exc
    click.echo(baseline_id)


@task_disk.command("compare")
@_WORKSPACE
@click.option("--from", "baseline_id", required=True, help="ID printed by task-disk baseline.")
@click.option("--json", "json_out", is_flag=True, help="Emit a compact summary without paths.")
@click.option("--details", is_flag=True, help="Show all changes with local paths.")
@click.pass_context
def compare_task(
    ctx: click.Context, workspace: Path, baseline_id: str, json_out: bool, details: bool
) -> None:
    """Compare the same workspace and selected worktrees with a baseline."""
    if json_out and details:
        raise click.UsageError("Use --json for the redacted summary or --details for local paths.")
    shell: Shell = ctx.obj["shell"]
    state_directory = load_app_settings().data_dir
    try:
        earlier = disk.TaskBaseline.load(state_directory / "task-snapshots", baseline_id)
        current = disk.workspace_for(shell, workspace)
        after = disk.measure(shell, current, earlier.scope, state_directory)
    except disk.TaskDiskError as exc:
        raise click.ClickException(str(exc)) from exc
    except OSError as exc:
        raise click.ClickException("Could not measure the workspace for comparison.") from exc
    changes = disk.compare(earlier.reading, after)
    if json_out:
        click.echo(json.dumps(disk.summary(baseline_id, earlier, after, changes)))
    else:
        _render(earlier.reading, after, changes, details=details)


def _render(
    before: disk.TaskReading,
    after: disk.TaskReading,
    changes: list[disk.Change],
    *,
    details: bool,
) -> None:
    click.echo(f"Disk change from {before.scanned_at} to {after.scanned_at}")
    click.echo(disk.COMPARISON_NOTE)
    for group, title in _GROUP_LABELS.items():
        click.echo(f"\n{title}")
        rows = disk.changed_rows(
            [change for change in changes if change.measurement.group == group]
        )
        for change in rows if details else rows[: disk.SUMMARY_LIMIT]:
            row = change.measurement
            label = row.name if group == "shared_caches" else repr(str(Path(row.root) / row.name))
            delta = change.delta_bytes
            amount = (
                "Unknown"
                if delta is None
                else f"{'+' if delta > 0 else '-'}{human_bytes(abs(delta))}"
            )
            click.echo(f"  {amount:>10}  {label}")
        if not rows:
            click.echo("  No measured change.")
        elif not details and len(rows) > disk.SUMMARY_LIMIT:
            click.echo("  Use --details to see all changes.")
    changes_in_scope = disk.scope_changes(before, after)
    for key, count in changes_in_scope.items():
        if count:
            click.echo(f"{key.replace('_', ' ')}: {count}")
