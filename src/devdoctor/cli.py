from __future__ import annotations

import json
import logging
import re
import sys
import webbrowser
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import click
from rich.console import Console
from rich.table import Table

from devdoctor import (
    cleanup_audit,
    coordination,
    discovery,
    duplicates,
    operations,
    recovery,
    registry,
)
from devdoctor import coverage as coverage_mod
from devdoctor import history as history_mod
from devdoctor.agent_cli import COMMANDS, AgentGroup, capabilities, emit, json_flag
from devdoctor.cleanup import UNANSWERED_MESSAGE, CleanupEvent, EntryResolved, build_script
from devdoctor.cleanup import run as cleanup_run
from devdoctor.config import AppSettings, load_app_settings
from devdoctor.history_log import AUDIT_SCHEMA_VERSION
from devdoctor.logging_config import configure_logging
from devdoctor.planning import preview_data
from devdoctor.ports import RealShell, Shell
from devdoctor.providers.base import Provider
from devdoctor.providers.git_worktrees import GitWorktreeProvider
from devdoctor.rendering import (
    CleanupPresenter,
    render_diff_table,
    render_history,
    render_history_run,
    render_report_table,
    spinner,
)
from devdoctor.review import create_review_link
from devdoctor.storage import build_storage
from devdoctor.task_disk_cli import task_disk
from devdoctor.types import Choice, CleanResult, CleanupOpts, Entry, Report, Risk, ScanFilters
from devdoctor.units import human_bytes, parse_duration

_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([KMGT]?)$", re.IGNORECASE)
_SIZE_MULT = {"": 1, "K": 1_000, "M": 1_000_000, "G": 1_000_000_000, "T": 1_000_000_000_000}
_MIN_SNAPSHOTS_FOR_DIFF = 2


def _open_browser_when_ready(
    health_url: str,
    open_url: str,
    *,
    timeout_s: float = 15.0,
    poll_interval_s: float = 0.1,
) -> None:
    """Open the default browser once the server responds, from a daemon thread.

    Polls `health_url` until it answers (or `timeout_s` elapses, in which case
    it gives up silently). This avoids racing uvicorn's socket bind: opening
    the browser before the server is listening paints a "can't connect" page.
    """
    # Lazy stdlib imports: only the `serve` path needs any of this.
    import contextlib  # noqa: PLC0415
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415
    import webbrowser  # noqa: PLC0415

    def _poll_then_open() -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(health_url, timeout=1.0):
                    break
            except Exception:  # best effort; any startup-race error → retry
                # urlopen can raise OSError, HTTPError, or http.client.* errors
                # (e.g. RemoteDisconnected, which is not an OSError) while the
                # server is still binding. Any of them just means "not ready".
                time.sleep(poll_interval_s)
        else:
            return  # server never came up; don't open a broken page
        with contextlib.suppress(Exception):
            webbrowser.open(open_url)

    threading.Thread(target=_poll_then_open, name="devdoctor-open-browser", daemon=True).start()


def _pick_free_port() -> int:
    """Ask the kernel for an unused TCP port on 127.0.0.1.

    We pick the port up-front (rather than letting uvicorn bind port=0) so
    we can build `allowed_hosts` with the concrete port BEFORE uvicorn
    starts — the host-header middleware needs the exact host:port to
    accept requests.
    """
    import socket  # noqa: PLC0415 - stdlib; lazy to keep CLI import lightweight

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _parse_size(s: str) -> int:
    m = _SIZE_RE.match(s)
    if not m:
        raise click.BadParameter(f"invalid size {s!r}; use e.g. 500M, 2G, 100K, or an integer")
    return int(float(m.group(1)) * _SIZE_MULT[m.group(2).upper()])


def _parse_risks(values: tuple[str, ...]) -> frozenset[Risk] | None:
    if not values:
        return None
    flat: list[str] = []
    for v in values:
        flat.extend(v.split(","))
    try:
        return frozenset(Risk(v.strip()) for v in flat if v.strip())
    except ValueError as e:
        raise click.BadParameter(str(e)) from e


def _add_coverage_detail(report: Report, wanted: bool) -> None:
    """Fill in the largest unclassified directories; a walk of the home directory."""
    if wanted and report.coverage is not None:
        report.coverage = coverage_mod.detail(report.coverage, report.entries, Path.home())


def _sort_entries(report: Report, sort_by: str) -> None:
    """Reorder a report in place; a scan arrives sorted by size."""
    if sort_by == "age":
        # Oldest first; an entry of unknown age goes last. The sort is stable, so
        # entries of equal age keep their size order.
        report.entries = operations.sort_by_age(report)


def _parse_older_than(value: str | None) -> float | None:
    """The instant before which an entry must have been last modified, or None."""
    if value is None:
        return None
    try:
        return datetime.now(UTC).timestamp() - parse_duration(value)
    except ValueError as e:
        raise click.BadParameter(str(e), param_hint="--older-than") from e


_OLDER_THAN_HELP = (
    "Include only entries untouched for at least this long (e.g. 12h, 90d, 2w, 6mo, 1y). "
    "Entries of unknown age are left out."
)


def _parse_providers(values: tuple[str, ...], known: list[Provider]) -> frozenset[str] | None:
    """The provider names a command was limited to; repeatable or comma-separated.

    The names decide which providers run at all (``discovery.scan``), so a typo
    would scan nothing and report nothing. It is a usage error instead.
    """
    names = [name.strip() for value in values for name in value.split(",") if name.strip()]
    if not names:
        return None
    known_names = {provider.name for provider in known}
    unknown = sorted(set(names) - known_names)
    if unknown:
        noun = "provider" if len(unknown) == 1 else "providers"
        raise click.BadParameter(
            f"unknown {noun}: {', '.join(unknown)} (list them with `devdoctor providers`)",
            param_hint="--provider",
        )
    return frozenset(names)


def _record_run(
    job: recovery.Job,
    settings: AppSettings,
    report: Report,
    presenter: CleanupPresenter,
    results: list[CleanResult],
    free_before: int | None,
    free_after: int | None,
    outcome: str | None = None,
) -> dict[str, object]:
    """Append the run to the audit log the web UI shares; never fails the run."""
    event = cleanup_audit.build_event(
        results,
        outcome or cleanup_audit.run_outcome(results),
        source="cli",
        job_id=job.id,
        plan=presenter.plan,
        entries=report.entries,
        free_before=free_before,
        free_after=free_after,
    )
    event["schema_version"] = AUDIT_SCHEMA_VERSION
    storage = None
    try:
        storage = build_storage(settings)
        storage.append_audit_event(event)
    except Exception:
        event["persisted"] = False
        logging.getLogger(__name__).warning(
            "cleanup audit write failed; run not recorded", exc_info=True
        )
    changed = outcome == "interrupted" or any(r.status in {"ok", "error"} for r in results)
    if storage is not None and changed:
        try:
            storage.clear_disk_dashboard_summary()
        except Exception:
            logging.getLogger(__name__).warning("failed to clear dashboard summary", exc_info=True)
    job.finish()
    return event


def _find_run(events: list[dict[str, object]], ref: str) -> dict[str, object] | None:
    if ref.isdigit():
        index = int(ref)
        return events[index - 1] if 1 <= index <= len(events) else None
    return next((e for e in events if e.get("job_id") == ref), None)


def _finish_run(audit: dict[str, object], results: list[CleanResult], json_out: bool) -> None:
    if json_out:
        emit(audit)
    if any(r.status == "error" for r in results):
        sys.exit(2)
    if json_out and any(r.message == UNANSWERED_MESSAGE for r in results):
        sys.exit(3)


def _clean_scan(
    shell: Shell,
    providers: list[Provider],
    filters: ScanFilters,
    ids: tuple[str, ...],
    presenter: CleanupPresenter,
) -> Report:
    if not ids:
        return discovery.scan(
            providers, filters, datetime.now(UTC), on_progress=presenter.scan_progress
        )
    report = operations.scan_selection(shell, list(ids)).filter(
        providers=filters.providers, risks=filters.risks, modified_before=filters.modified_before
    )
    if {e.id for e in report.entries} != set(ids):
        raise click.UsageError("Selected entries do not match the filters")
    return report


def _execute_cleanup(
    shell: Shell,
    report: Report,
    presenter: CleanupPresenter,
    fd: int,
    approvals: tuple[str, ...],
    json_out: bool,
    yes_all: bool,
    yes_safe: bool,
    allow_dangerous: bool,
    providers: frozenset[str] | None,
) -> None:
    settings = load_app_settings()
    job = recovery.Job.start(fd, settings.data_dir, "cli", lambda: build_storage(settings))
    measurement = cleanup_audit.Measurement()

    def confirm(message: str) -> bool:
        if not yes_all and not presenter.confirm(message):
            return False
        measurement.start(presenter.plan)
        job.checkpoint(presenter.plan)
        return True

    # Kept outside the run so an interrupted one can still say what it deleted.
    resolved: list[CleanResult] = []

    approved = set(approvals)

    def decide(entry: Entry) -> Choice:
        if entry.id in approved:
            return "y"
        return "unanswered" if json_out else presenter.prompt_choice(entry)

    def on_event(event: CleanupEvent) -> None:
        if isinstance(event, EntryResolved):
            resolved.append(event.result)
            job.record(event.result)
        presenter.on_event(event)

    try:
        with coordination.command(fd), presenter.executing():
            results = cleanup_run(
                report,
                shell=shell,
                prompt_choice=decide,
                confirm=confirm,
                opts=CleanupOpts(
                    execute=True,
                    yes_safe=yes_safe,
                    allow_dangerous=allow_dangerous,
                    providers=providers,
                    skip_missing_paths=True,
                ),
                # Re-check each worktree immediately before removing it (#110).
                verify=GitWorktreeProvider(shell).verify_removable,
                on_event=on_event,
            )
    except KeyboardInterrupt:
        # A run interrupted mid-flight still gets a summary line and an audit
        # record — silence here is exactly what spec issue #126 complains about.
        free_before, free_after = measurement.before, measurement.finish()
        presenter.summary(
            resolved,
            free_before=free_before,
            free_after=free_after,
            reclaimed_bytes=cleanup_audit.estimated_reclaimed_bytes(report.entries, resolved),
        )
        audit = _record_run(
            job,
            settings,
            report,
            presenter,
            resolved,
            free_before,
            free_after,
            outcome="interrupted",
        )
        if json_out:
            emit(audit)
        sys.exit(130)
    free_before, free_after = measurement.before, measurement.finish()
    reclaimed_bytes = cleanup_audit.estimated_reclaimed_bytes(report.entries, results)
    presenter.summary(
        results,
        free_before=free_before,
        free_after=free_after,
        reclaimed_bytes=reclaimed_bytes,
    )
    audit = _record_run(job, settings, report, presenter, results, free_before, free_after)
    _finish_run(audit, results, json_out)


def build_cli(shell: Shell | None = None) -> click.Group:  # noqa: PLR0915
    # Many statements because this function wires up every subcommand via
    # nested @cli.command closures; splitting it into modules would hurt
    # readability without reducing complexity.
    sh = shell or RealShell()

    @click.group(cls=AgentGroup)
    @click.option(
        "-v",
        "--verbose",
        is_flag=True,
        help="Enable debug logging to stderr (INFO otherwise).",
    )
    @click.pass_context
    def cli(ctx: click.Context, verbose: bool) -> None:
        ctx.ensure_object(dict)
        ctx.obj["shell"] = sh
        configure_logging(verbose)

    @cli.command(name="duplicates")
    @click.option("--json", "json_out", is_flag=True, help="Emit duplicate groups as JSON.")
    @click.option("--min-size", default="50M", show_default=True, help="Minimum file size.")
    def duplicate_files(json_out: bool, min_size: str) -> None:
        """Find exact copies in personal and project folders for manual review."""
        minimum = _parse_size(min_size)
        if minimum < 1:
            raise click.BadParameter("use a positive size", param_hint="--min-size")
        result = duplicates.find_duplicates(Path.home(), minimum)
        if json_out:
            click.echo(json.dumps(asdict(result)))
            return
        count = len(result.groups)
        noun = "group" if count == 1 else "groups"
        click.echo(
            f"{count} duplicate {noun} · {human_bytes(result.repeated_bytes)} "
            f"repeated · {result.files_hashed} files hashed · {result.skipped} skipped"
        )
        if result.groups:
            click.echo("Dangerous · Review only. Repeated bytes may share physical storage.")
        for group in result.groups:
            click.echo(f"\n{len(group.paths)} copies · {human_bytes(group.size_bytes)} each")
            for path in group.paths:
                click.echo(f"  {path if path.isprintable() else ascii(path)}")

    @cli.command()
    @click.option("--json", "json_out", is_flag=True, help="Emit Report JSON to stdout.")
    @click.option("--min-size", default=None, help="Filter entries below this size (e.g. 100M).")
    @click.option(
        "--risk",
        "risk",
        multiple=True,
        help="Include only these risks (repeatable or comma-separated).",
    )
    @click.option(
        "--provider",
        "providers",
        multiple=True,
        help="Run only these providers (repeatable or comma-separated).",
    )
    @click.option("--older-than", "older_than", default=None, help=_OLDER_THAN_HELP)
    @click.option(
        "--sort",
        "sort_by",
        type=click.Choice(["size", "age"]),
        default="size",
        show_default=True,
        help="Order entries by size, or by age with the longest untouched first.",
    )
    @click.option(
        "--coverage",
        "with_coverage",
        is_flag=True,
        help=(
            "Also size the home directory outside every classified path and list the "
            "largest directories no provider accounts for. Slow: it walks what the "
            "scan did not."
        ),
    )
    @click.pass_context
    def scan(
        ctx: click.Context,
        json_out: bool,
        min_size: str | None,
        risk: tuple[str, ...],
        providers: tuple[str, ...],
        older_than: str | None,
        sort_by: str,
        with_coverage: bool,
    ) -> None:
        """Find reclaimable space; read-only."""
        providers_list = registry.load_providers(ctx.obj["shell"])
        filters = ScanFilters(
            min_size_bytes=_parse_size(min_size) if min_size else 0,
            risks=_parse_risks(risk),
            providers=_parse_providers(providers, providers_list),
            modified_before=_parse_older_than(older_than),
        )
        if with_coverage and not filters.is_unfiltered:
            raise click.UsageError(
                "--coverage describes the whole scan; drop the filters to use it"
            )
        console = Console()
        if json_out:
            report = discovery.scan(providers_list, filters, datetime.now(UTC))
            _add_coverage_detail(report, with_coverage)
            _sort_entries(report, sort_by)
            click.echo(report.to_json())
            return
        with spinner(console, "Scanning..."):
            report = discovery.scan(providers_list, filters, datetime.now(UTC))
        if with_coverage:
            with spinner(console, "Sizing what no provider accounts for..."):
                _add_coverage_detail(report, with_coverage)
        _sort_entries(report, sort_by)
        render_report_table(console, report)

    @cli.command()
    @json_flag
    @click.option(
        "--provider",
        "providers",
        multiple=True,
        help="Run only these providers (repeatable or comma-separated).",
    )
    @click.option(
        "-o",
        "--output",
        type=click.Path(dir_okay=False, path_type=Path),
        default=None,
    )
    @click.pass_context
    def recipe(
        ctx: click.Context, providers: tuple[str, ...], output: Path | None, json_out: bool
    ) -> None:
        providers_list = registry.load_providers(ctx.obj["shell"])
        report = discovery.scan(
            providers_list,
            ScanFilters(providers=_parse_providers(providers, providers_list)),
            datetime.now(UTC),
        )
        script = build_script(report)
        if output is not None:
            output.write_text(script)
        if json_out:
            emit({"script": script, "output": output})
        elif output is None:
            click.echo(script)

    @cli.command()
    @json_flag
    @click.option(
        "--provider",
        "providers",
        multiple=True,
        help="Run only these providers (repeatable or comma-separated).",
    )
    @click.option(
        "--risk",
        "risk",
        multiple=True,
        help=(
            "Include only these risks (safe, reclaimable, dangerous; "
            "repeatable or comma-separated)."
        ),
    )
    @click.option(
        "--entry-id",
        "entry_ids",
        multiple=True,
        help="Select an exact scan entry ID. Repeat for more entries.",
    )
    @click.option(
        "--approve",
        "approvals",
        multiple=True,
        help="Approve a specific --entry-id after human review. Requires --plan-id.",
    )
    @click.option("--plan-id", help="Refuse if the fresh selection differs from this preview.")
    @click.option("--execute", is_flag=True, help="Run the cleanup. Without it, preview only.")
    @click.option(
        "--yes-safe", is_flag=True, help="Approve safe entries without a per-entry prompt."
    )
    @click.option(
        "--yes",
        "yes_all",
        is_flag=True,
        help=(
            "The plan still prints in text mode. Skip the final confirmation. "
            "Approve entries separately with --yes-safe or --approve."
        ),
    )
    @click.option(
        "--allow-dangerous",
        is_flag=True,
        help="Offer dangerous entries too (they are skipped otherwise).",
    )
    @click.option("--older-than", "older_than", default=None, help=_OLDER_THAN_HELP)
    @click.pass_context
    def clean(
        ctx: click.Context,
        entry_ids: tuple[str, ...],
        approvals: tuple[str, ...],
        plan_id: str | None,
        providers: tuple[str, ...],
        risk: tuple[str, ...],
        execute: bool,
        yes_safe: bool,
        yes_all: bool,
        allow_dangerous: bool,
        older_than: str | None,
        json_out: bool,
    ) -> None:
        """Clean up caches found by a scan: preview by default, act with --execute."""
        # Every option is checked before the terminal: a typo should read as a typo.
        providers_list = registry.load_providers(ctx.obj["shell"])
        filters = ScanFilters(
            risks=_parse_risks(risk),
            providers=_parse_providers(providers, providers_list),
            modified_before=_parse_older_than(older_than),
        )
        if approvals and (not execute or not plan_id or not set(approvals) <= set(entry_ids)):
            raise click.UsageError(
                "--approve requires --execute, --plan-id and matching --entry-id"
            )
        if execute and json_out and not yes_all:
            raise click.UsageError("JSON execution requires explicit final confirmation with --yes")
        if execute and not yes_all and not sys.stdin.isatty():
            raise click.ClickException("no terminal to confirm on; pass --yes to run unattended")
        fd = ctx.with_resource(coordination.exclusive()) if execute else None
        console = Console(stderr=json_out, quiet=json_out)
        presenter = CleanupPresenter(console)
        with presenter.scanning():
            report = _clean_scan(ctx.obj["shell"], providers_list, filters, entry_ids, presenter)
        if json_out or plan_id is not None:
            proposal = preview_data(report, yes_safe=yes_safe, allow_dangerous=allow_dangerous)
            if plan_id is not None and proposal["plan_id"] != plan_id:
                raise click.UsageError("Cleanup plan changed. Preview again before approval.")
            if (
                plan_id
                and execute
                and yes_all
                and set(approvals) != set(cast(list[str], proposal["requires_approval"]))
            ):
                raise click.UsageError(
                    "Pass --approve once per required entry or preview a narrower selection."
                )
            if json_out and not execute:
                emit(
                    {
                        **proposal,
                        "diagnostics": report.diagnostics,
                        "skipped_paths": report.skipped_paths,
                    }
                )
                return
        if not execute:
            render_report_table(console, report)
            console.print("[dim]Preview only — re-run with --execute to perform cleanup.[/]")
            return
        assert fd is not None
        _execute_cleanup(
            ctx.obj["shell"],
            report,
            presenter,
            fd,
            approvals,
            json_out,
            yes_all,
            yes_safe,
            allow_dangerous,
            filters.providers,
        )

    @cli.command()
    @json_flag
    @click.option("--note", default=None)
    @click.pass_context
    def snapshot(ctx: click.Context, note: str | None, json_out: bool) -> None:
        epoch = coordination.generation()
        providers_list = registry.load_providers(ctx.obj["shell"])
        with spinner(Console(quiet=json_out), "Scanning..."):
            report = discovery.scan(providers_list, ScanFilters(), datetime.now(UTC))
        if note:
            report.note = note
        with coordination.publishing(epoch) as current:
            if not current:
                raise click.ClickException("Cleanup overlapped this scan. Take a new snapshot.")
            target = build_storage(load_app_settings()).write_disk_snapshot(report)
        if json_out:
            emit(target)
        else:
            click.echo(f"wrote {target.path}")

    @cli.command()
    @json_flag
    @click.option("--from", "from_", default=None, help="Path to earlier snapshot.")
    @click.option("--to", "to_", default=None, help="Path to later snapshot, or 'live'.")
    @click.pass_context
    def diff(ctx: click.Context, from_: str | None, to_: str | None, json_out: bool) -> None:
        storage = build_storage(load_app_settings())
        recent = storage.list_disk_snapshots(limit=2, kind=None)
        if from_:
            before_path = Path(from_)
            before = (
                history_mod.load_snapshot(before_path)
                if before_path.is_file()
                else storage.load_disk_snapshot(from_)
            )
        elif len(recent) >= _MIN_SNAPSHOTS_FOR_DIFF:
            before = storage.load_disk_snapshot(recent[-1].name)
        else:
            raise click.UsageError("need at least two snapshots, or pass --from")

        if to_ == "live" or (to_ is None and len(recent) < _MIN_SNAPSHOTS_FOR_DIFF):
            providers_list = registry.load_providers(ctx.obj["shell"])
            after = discovery.scan(providers_list, ScanFilters(), datetime.now(UTC))
        elif to_:
            after_path = Path(to_)
            after = (
                history_mod.load_snapshot(after_path)
                if after_path.is_file()
                else storage.load_disk_snapshot(to_)
            )
        else:
            after = storage.load_disk_snapshot(recent[0].name)

        d = history_mod.diff(before, after)
        if json_out:
            emit(d)
        else:
            render_diff_table(Console(), d)

    @cli.command()
    @json_flag
    @click.pass_context
    def providers(ctx: click.Context, json_out: bool) -> None:
        providers_list = registry.load_providers(ctx.obj["shell"])
        console = Console()
        if json_out:
            emit(operations.provider_info(providers_list))
            return
        table = Table(title="providers")
        table.add_column("Family")
        table.add_column("Name")
        table.add_column("Risk")
        table.add_column("Platforms")
        table.add_column("Available")
        for p in providers_list:
            table.add_row(
                p.family,
                p.name,
                p.risk.value,
                ",".join(p.platforms),
                "yes" if p.available() else "no",
            )
        console.print(table)

    @cli.command()
    @click.argument("ref", required=False)
    @click.option("--limit", default=20, show_default=True, help="Runs to list.")
    @click.option("--json", "json_out", is_flag=True, help="Emit the raw audit events.")
    @click.pass_context
    def history(ctx: click.Context, ref: str | None, limit: int, json_out: bool) -> None:
        """Past cleanup runs: list them, or show one by number (1 = newest) or web job id."""
        del ctx
        settings = load_app_settings()
        storage = build_storage(settings)
        recovery.recover(settings.data_dir, storage)
        events = [e for e in storage.read_audit_events(limit=None) if e.get("type") == "cleanup"]
        console = Console()
        if ref is None:
            shown = events[:limit]
            if json_out:
                click.echo(json.dumps(shown, indent=2))
                return
            render_history(console, shown)
            return
        run = _find_run(events, ref)
        if run is None:
            raise click.ClickException(f"no cleanup run {ref!r}")
        if json_out:
            click.echo(json.dumps(run, indent=2))
            return
        render_history_run(console, run)

    @cli.command()
    @json_flag
    @click.option(
        "--port", type=click.IntRange(1, 65535), required=True, help="Running local UI port."
    )
    @click.option(
        "--provider", "providers", multiple=True, required=True, help="Suggested provider ID."
    )
    @click.option(
        "--open", "open_browser", is_flag=True, help="Open the review in the default browser."
    )
    @click.option(
        "--review-id",
        "review_ids",
        multiple=True,
        help="Match an exact finding from diagnose --json. Repeat for multiple findings.",
    )
    def review(
        port: int,
        providers: tuple[str, ...],
        review_ids: tuple[str, ...],
        open_browser: bool,
        json_out: bool,
    ) -> None:
        """Print a local link to review cleanup recommendations."""
        url = create_review_link(port, providers, review_ids)
        if json_out:
            emit({"url": url})
        else:
            click.echo(url)
        if not open_browser:
            return
        try:
            if webbrowser.open(url):
                return
        except webbrowser.Error:
            pass
        click.echo("Open the printed link in your browser.", err=True)

    @cli.command()
    @json_flag
    @click.option(
        "--port",
        default=0,
        type=int,
        help="Port to bind (0 = random free port).",
    )
    @click.option(
        "--no-browser",
        is_flag=True,
        help="Do not auto-open the default browser.",
    )
    @click.pass_context
    def serve(ctx: click.Context, port: int, no_browser: bool, json_out: bool) -> None:
        """Launch the local web UI."""
        # Imports are intentionally lazy: the `web` extra is optional, so we
        # only import uvicorn and the FastAPI app when `serve` is actually
        # invoked. Without the extra, users get a friendly install hint
        # instead of an ImportError at CLI startup.
        try:
            import uvicorn  # noqa: PLC0415 - lazy: optional `web` extra

            from devdoctor.web.factory import create_app  # noqa: PLC0415 - lazy
        except ImportError as exc:
            raise click.ClickException(
                "devdoctor serve requires the 'web' extra. Install with:\n"
                "  uv tool install '.[web]' --force"
            ) from exc

        bind_port = port or _pick_free_port()
        allowed_hosts = {f"127.0.0.1:{bind_port}", f"localhost:{bind_port}"}
        app = create_app(
            ctx.obj["shell"], allowed_hosts=allowed_hosts, cli_capabilities=capabilities(cli)
        )

        url = f"http://127.0.0.1:{bind_port}"
        if json_out:
            emit({"url": url, "port": bind_port})
        else:
            click.echo(f"DevDoctor web UI -> {url}\nCtrl-C to stop.")

        if not no_browser:
            # Open the browser only once the server actually answers — opening
            # before the bind races uvicorn's startup and paints a "can't
            # connect" page. A daemon thread polls /api/health briefly, then
            # opens (or gives up silently). Swallow every error: headless CI,
            # missing DISPLAY, broken BROWSER env var, Safari AppleScript
            # hiccups — none of these should stop the server from starting.
            _open_browser_when_ready(f"{url}/api/health", url)

        try:
            uvicorn.run(app, host="127.0.0.1", port=bind_port, log_level="info")
        except OSError as exc:
            click.echo(
                f"Could not bind port {bind_port}: {exc}.\nTry --port 0 for a free one.",
                err=True,
            )
            ctx.exit(1)

    for command in COMMANDS:
        cli.add_command(command)
    cli.add_command(task_disk)
    return cli


def main() -> None:
    build_cli()(standalone_mode=True)


if __name__ == "__main__":
    main()
