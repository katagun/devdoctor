"""Structured CLI operations. No HTTP server or browser required."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

import click
from pydantic_core import to_jsonable_python

from devdoctor import __version__, diagnosis, operations, recovery
from devdoctor.config import load_app_settings
from devdoctor.contracts import (
    AppSettingsPatch,
    MemoryActionExecuteRequest,
    MemoryPlanRequest,
    MemorySnapshotCreate,
)
from devdoctor.dashboard import filter_disk_dashboard_summary
from devdoctor.memory import service
from devdoctor.settings import apply_settings, settings_info
from devdoctor.storage import build_storage
from devdoctor.types import SnapshotKind


def emit(value: object, json_out: bool = True) -> None:
    click.echo(json.dumps(to_jsonable_python(value), indent=None if json_out else 2))


class AgentGroup(click.Group):
    """Keep diagnostics off stdout and make usage and operation failures parseable."""

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except (click.ClickException, OSError, sqlite3.Error, ValueError) as exc:
            error = exc if isinstance(exc, click.ClickException) else click.ClickException(str(exc))
            if not ctx.meta.get("json"):
                raise error from None
            emit({"error": {"code": error.exit_code, "message": error.format_message()}})
            raise click.exceptions.Exit(error.exit_code) from None

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        ctx.meta["json"] = "--json" in args
        return super().parse_args(ctx, args)


json_flag = click.option("--json", "json_out", is_flag=True, help="Emit machine-readable JSON.")


def _memory() -> service.MemoryContext:
    return service.MemoryContext(click.get_current_context().obj["shell"], build_storage())


@click.group()
def memory() -> None:
    """Inspect memory, compare snapshots, plan workloads and confirm actions."""


@memory.command("scan")
@json_flag
@click.option("--provider", multiple=True)
@click.option("--record/--no-record", default=False, help="Save a memory observation.")
@click.option("--record-min-interval-ms", type=click.IntRange(min=0), default=10000)
def scan(
    json_out: bool, provider: tuple[str, ...], record: bool, record_min_interval_ms: int
) -> None:
    emit(
        service.memory(_memory(), record, record_min_interval_ms, ",".join(provider) or None),
        json_out,
    )


@memory.command("history")
@json_flag
@click.option("--limit", type=click.IntRange(1, 2000), default=200)
def history(json_out: bool, limit: int) -> None:
    emit(service.memory_history(_memory(), limit), json_out)


@memory.command("snapshot")
@json_flag
@click.option("--note")
@click.option("--provider", multiple=True)
def snapshot(json_out: bool, note: str | None, provider: tuple[str, ...]) -> None:
    emit(
        service.create_memory_snapshot(
            MemorySnapshotCreate(note=note), _memory(), ",".join(provider) or None
        ),
        json_out,
    )


@memory.command("snapshots")
@json_flag
@click.argument("name", required=False)
@click.option("--limit", type=click.IntRange(1, 1000))
def memory_snapshots(json_out: bool, name: str | None, limit: int | None) -> None:
    """List memory snapshots or show NAME."""
    ctx = _memory()
    emit(
        service.get_memory_snapshot(name, ctx)
        if name
        else service.list_memory_snapshots(ctx, limit),
        json_out,
    )


@memory.command("diff")
@json_flag
@click.option("--from", "before", required=True)
@click.option("--to", "after", required=True)
def diff(json_out: bool, before: str, after: str) -> None:
    emit(service.diff_memory_snapshots(before, after, _memory()), json_out)


@memory.command("providers")
@json_flag
def providers(json_out: bool) -> None:
    emit(service.memory_providers(_memory()), json_out)


@memory.command("sources")
@json_flag
def sources(json_out: bool) -> None:
    emit(service.memory_sources(_memory()), json_out)


@memory.command("workloads")
@json_flag
def workloads(json_out: bool) -> None:
    emit(service.memory_workloads(), json_out)


@memory.command("plan")
@json_flag
@click.option("--workload-id")
@click.option("--custom-label")
@click.option("--custom-required-bytes", type=click.IntRange(min=1))
@click.option("--safety-margin-bytes", type=click.IntRange(min=0))
@click.option("--provider", multiple=True)
def plan(json_out: bool, provider: tuple[str, ...], **kwargs: Any) -> None:
    """Estimate whether a preset or custom workload fits."""
    selected = [name for item in provider for name in item.split(",")]
    emit(
        service.memory_plan(MemoryPlanRequest(**kwargs, providers=selected or None), _memory()),
        json_out,
    )


@memory.command("action")
@json_flag
@click.option("--action", required=True, help="JSON action object from memory scan.")
@click.option("--confirm", is_flag=True, required=True, help="Confirm this specific action.")
def action(json_out: bool, action: str, confirm: bool) -> None:
    """Execute one explicitly confirmed memory action."""
    body = MemoryActionExecuteRequest.model_validate_json(action)
    result = service.memory_action(body.model_copy(update={"confirmed": confirm}), _memory())
    emit(result, json_out)
    if result.status != "ok":
        raise click.exceptions.Exit(2)


@click.command()
@json_flag
@click.argument("name", required=False)
@click.option("--kind", type=click.Choice(["manual", "auto", "all"]), default="all")
@click.option("--limit", type=click.IntRange(min=1))
def snapshots(json_out: bool, name: str | None, kind: str, limit: int | None) -> None:
    """List disk snapshots or show NAME."""
    store = build_storage()
    if name:
        emit(json.loads(store.load_disk_snapshot(name).to_json()), json_out)
    else:
        emit(
            store.list_disk_snapshots(
                limit=limit, kind=None if kind == "all" else SnapshotKind(kind)
            ),
            json_out,
        )


@click.command()
@json_flag
@click.option("--storage-backend", type=click.Choice(["sqlite", "filesystem"]))
@click.option("--sqlite-path")
@click.option("--data-dir")
def settings(json_out: bool, **kwargs: str | None) -> None:
    """Inspect settings or persist supplied storage options."""
    current = load_app_settings()
    if any(value is not None for value in kwargs.values()):
        current, _ = apply_settings(current, AppSettingsPatch.model_validate(kwargs))
    emit(settings_info(current), json_out)


@click.command()
@json_flag
@click.pass_context
def diagnose(ctx: click.Context, json_out: bool) -> None:
    """Report free space and top disk findings without paths or cleanup actions."""
    emit(diagnosis.diagnose(ctx.obj["shell"]), json_out)


@click.command("disk-usage")
@json_flag
def disk_usage(json_out: bool) -> None:
    """Show volume totals and free space."""
    emit(operations.disk_usage(), json_out)


@click.command()
@json_flag
@click.option("--provider", multiple=True)
def dashboard(json_out: bool, provider: tuple[str, ...]) -> None:
    """Show the cached disk summary, or null before the first full web scan."""
    settings = load_app_settings()
    storage = build_storage(settings)
    busy = recovery.recover(settings.data_dir, storage)
    summary = None if busy else storage.load_disk_dashboard_summary()
    names = frozenset(part for item in provider for part in item.split(",")) or None
    emit(None if summary is None else filter_disk_dashboard_summary(summary, names), json_out)


@click.command()
@json_flag
@click.option("--limit", type=click.IntRange(min=1), default=200)
def timeline(json_out: bool, limit: int) -> None:
    """Show cleanup, memory action and disk snapshot events."""
    emit(operations.timeline(build_storage(), limit), json_out)


def parameter_info(param: click.Parameter) -> dict[str, object]:
    option = param if isinstance(param, click.Option) else None
    return {
        "name": param.name,
        "flags": [*option.opts, *option.secondary_opts] if option else [],
        "required": param.required,
        "repeatable": param.multiple or param.nargs == -1,
        "is_flag": bool(option and option.is_flag),
        "type": param.type.name,
        "choices": list(param.type.choices) if isinstance(param.type, click.Choice) else None,
        "help": option.help if option else None,
    }


def command_info(group: click.Group) -> dict[str, object]:
    return {
        name: command_info(command)
        if isinstance(command, click.Group)
        else {
            "options": [
                opt
                for p in command.params
                for opt in (*p.opts, *p.secondary_opts)
                if opt.startswith("-")
            ],
            "parameters": [parameter_info(p) for p in command.params],
            "arguments": [p.name for p in command.params if isinstance(p, click.Argument)],
        }
        for name, command in sorted(group.commands.items())
    }


def capabilities(group: click.Group) -> dict[str, object]:
    return {"version": __version__, "commands": command_info(group), "openapi": "/openapi.json"}


@click.command("capabilities")
@json_flag
@click.pass_context
def describe(ctx: click.Context, json_out: bool) -> None:
    """Discover installed commands, options and the local OpenAPI location."""
    root = ctx.find_root().command
    assert isinstance(root, click.Group)
    emit(capabilities(root), json_out)


COMMANDS: Sequence[click.Command] = (
    memory,
    settings,
    snapshots,
    diagnose,
    disk_usage,
    dashboard,
    timeline,
    describe,
)
