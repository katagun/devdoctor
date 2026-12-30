from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from devdoctor import cleanup as cleanup_mod
from devdoctor import cleanup_audit, history_log
from devdoctor.planning import plan_data
from devdoctor.recovery import Job
from devdoctor.storage.base import StorageBackend
from devdoctor.subprocess_stream import OnChunk
from devdoctor.types import (
    AsyncRunLine,
    Choice,
    CleanResult,
    CleanupOpts,
    Entry,
    Report,
    ShellResult,
)

logger = logging.getLogger(__name__)
EVENT_CAPACITY = 64
POLL_DECISION_SECONDS = 15 * 60.0


async def journal_io[T](operation: Callable[[], T]) -> T:
    """Never release the lease while a cancelled caller's worker is still writing."""
    task = asyncio.create_task(asyncio.to_thread(operation))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


@dataclass
class CleanupRunner:
    """Drives the cleanup state machine with web-side callables and emits events.

    Events are dicts of the shape expected by the SSE route:
      {"event": str, "data": dict}

    Iterates ``cleanup.iter_cleanup_events`` directly (rather than going through
    ``cleanup.run_async``) so that ``ExecuteStep.entry`` is available at the
    moment each recipe line runs. This keeps per-entry event attribution correct
    across multi-entry jobs where the selection phase (all prompts) completes
    before any execute phase starts.
    """

    report: Report
    opts: CleanupOpts
    run_line: AsyncRunLine | None = None
    stream_command: Callable[[tuple[str, ...], OnChunk], Awaitable[ShellResult]] | None = None
    # Re-checks a worktree immediately before removal (#110); None refuses every removal.
    verify: cleanup_mod.Verify | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    storage: StorageBackend | None = None
    job: Job | None = None
    invalidate_dashboard: Callable[[], None] | None = None
    refresh_providers: Callable[[frozenset[str]], dict[str, Any]] | None = None
    polling: bool = False
    pending: dict[str, Any] | None = None
    events: asyncio.Queue[dict[str, Any]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=EVENT_CAPACITY)
    )
    # Set once a client opens the event stream: a job nobody listens to can never
    # be answered, so the route cancels one that stays unheard.
    subscribed: asyncio.Event = field(default_factory=asyncio.Event)
    _pending_prompts: dict[str, asyncio.Future[Choice]] = field(default_factory=dict)
    _pending_confirm: asyncio.Future[bool] | None = None
    _task: asyncio.Task[list[CleanResult]] | None = None
    audit: dict[str, Any] | None = field(default=None, init=False)
    _running: bool = False
    _cancelled: bool = False
    _measurement: cleanup_audit.Measurement = field(default_factory=cleanup_audit.Measurement)
    _plan: tuple[cleanup_mod.PlannedEntry, ...] = ()

    async def _emit(self, event: dict[str, Any]) -> None:
        if not self.polling:
            # Prompts serialize execution. Leave room for a pending decision and
            # the final payload, which repeats every individual result.
            if event["event"].startswith("execute_") and self.events.qsize() >= EVENT_CAPACITY - 2:
                return
            await self.events.put(event)

    async def _decision[T](self, name: str, data: dict[str, Any], future: asyncio.Future[T]) -> T:
        self.pending = {"event": name, "data": data}
        try:
            await self._emit(self.pending)
            if self.polling:
                # An abandoned approval must not hold the only job slot indefinitely.
                try:
                    return await asyncio.wait_for(future, timeout=POLL_DECISION_SECONDS)
                except TimeoutError as exc:
                    raise asyncio.CancelledError from exc
            return await future
        finally:
            self.pending = None

    async def run(self) -> list[CleanResult]:
        results: list[CleanResult] = []
        affected_providers: set[str] = set()
        self._measurement.start(())
        error = None
        try:
            await self._drive(results, affected_providers)
        except asyncio.CancelledError:
            outcome = "cancelled"
        except Exception as exc:
            outcome = "error"
            error = str(exc)
        else:
            outcome = cleanup_audit.run_outcome(results)

        # Finish the audit before announcing completion. Clients can refresh
        # history immediately, and a failed UI refresh cannot change the outcome.
        free_before, free_after = self._measurement.before, self._measurement.finish()
        await self._write_audit(
            results, outcome, error=error, free_before=free_before, free_after=free_after
        )
        if error is not None:
            # EventSource reserves "error" for transport failures.
            await self._emit(
                {
                    "event": "job_error",
                    "data": {
                        "code": "internal",
                        "message": error,
                        **await self._provider_update(affected_providers, results),
                    },
                }
            )
        else:
            cancelled = outcome == "cancelled"
            await self._emit_done(
                results, free_before, free_after, affected_providers, cancelled=cancelled
            )
            if cancelled:
                raise asyncio.CancelledError
        return results

    async def _drive(self, results: list[CleanResult], affected_providers: set[str]) -> None:
        """Keep partial results available to the caller on cancellation or failure."""
        if self._cancelled:
            raise asyncio.CancelledError
        self._running = True
        gen = cleanup_mod.iter_cleanup_events(self.report, self.opts)
        try:
            event = next(gen)
            while True:
                if isinstance(event, cleanup_mod.PromptRequired):
                    choice = await self._prompt_choice(event.entry)
                    event = gen.send(choice)
                elif isinstance(event, cleanup_mod.ConfirmRequired):
                    self._plan = event.plan
                    confirmed = await self._confirm(event)
                    if confirmed and self.job is not None:
                        await journal_io(partial(self.job.checkpoint, event.plan))
                    event = gen.send(confirmed)
                elif isinstance(event, cleanup_mod.VerifyRequired):
                    event = gen.send(await cleanup_mod.answer_verify(self.verify, event.entry))
                elif isinstance(event, cleanup_mod.ExecuteStep):
                    affected_providers.add(event.entry.provider)
                    result = await self._run_execute_step(
                        event.entry,
                        event.argv,
                        event.line,
                    )
                    event = gen.send(result)
                else:  # EntryResolved is the final variant of CleanupEvent.
                    results.append(event.result)
                    if self.job is not None:
                        await journal_io(partial(self.job.record, event.result))
                    event = next(gen)
        except StopIteration:
            pass
        finally:
            # From here on a disconnect must not cancel the audit of a finished command.
            self._running = False
            if affected_providers:
                await self._invalidate()

    async def _invalidate(self) -> None:
        # Even an interrupted or failed command can change what a scan finds.
        if self.invalidate_dashboard is not None:
            try:
                await asyncio.to_thread(self.invalidate_dashboard)
            except Exception:
                logger.warning("cleanup: failed to clear dashboard summary", exc_info=True)

    async def _write_audit(
        self,
        results: list[CleanResult],
        outcome: str,
        *,
        error: str | None = None,
        free_before: int | None = None,
        free_after: int | None = None,
    ) -> None:
        """Persist the job outcome to the audit log. Errors here are non-fatal."""
        try:
            payload = cleanup_audit.build_event(
                results,
                outcome,
                source="web",
                plan=self._plan,
                entries=self.report.entries,
                job_id=self.id,
                error=error,
                free_before=free_before,
                free_after=free_after,
            )
            payload["schema_version"] = history_log.AUDIT_SCHEMA_VERSION
            self.audit = payload
            if self.storage is not None:
                await asyncio.to_thread(self.storage.append_audit_event, payload)
            else:
                await asyncio.to_thread(history_log.append_event, payload)
        except Exception:
            if self.audit is not None:
                self.audit["persisted"] = False
            # Never let audit logging break the job outcome — but a silently
            # dropped AUDIT record is exactly the kind of failure that must not
            # vanish, so log it (with traceback) before swallowing.
            logger.warning(
                "cleanup audit write failed for job %s (outcome=%s); event not persisted",
                self.id,
                outcome,
                exc_info=True,
            )

    async def _run_execute_step(
        self,
        entry: Entry,
        argv: tuple[str, ...],
        display_line: str,
    ) -> ShellResult:
        """Emit execute_start, stream progress, return the final ShellResult."""
        await self._emit(
            {
                "event": "execute_start",
                "data": {"entry_id": entry.id, "cmd": display_line},
            }
        )

        async def on_chunk(stream: str, text: str) -> None:
            await self._emit(
                {
                    "event": "execute_progress",
                    "data": {"entry_id": entry.id, "stream": stream, "chunk": text},
                }
            )

        if self.stream_command is not None:
            return await self.stream_command(argv, on_chunk)
        assert self.run_line is not None
        return await self.run_line(argv)

    async def _prompt_choice(self, entry: Entry) -> Choice:
        fut: asyncio.Future[Choice] = asyncio.get_running_loop().create_future()
        self._pending_prompts[entry.id] = fut
        return await self._decision(
            "prompt",
            {
                "entry_id": entry.id,
                "label": entry.label,
                "risk": entry.risk.value,
                "size_bytes": entry.display_bytes,
                "footprint_bytes": entry.footprint_bytes,
                "reclaimable_bytes": entry.reclaimable_bytes,
                "shared_bytes": entry.shared_bytes,
                "recipe": entry.recipe_lines(),
            },
            fut,
        )

    async def _confirm(self, event: cleanup_mod.ConfirmRequired) -> bool:
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending_confirm = fut
        data = plan_data(event, yes_safe=self.opts.yes_safe)
        data["summary"] = cleanup_mod._confirm_summary(event)
        data["requires_approval"] = []
        confirmed = await self._decision("awaiting_confirm", data, fut)
        if confirmed:
            self._measurement = cleanup_audit.Measurement()
            await asyncio.to_thread(self._measurement.start, event.plan)
        return confirmed

    def _result_payloads(self, results: list[CleanResult]) -> list[dict[str, Any]]:
        unknown_ids = {entry.id for entry in self.report.entries if entry.reclaimable_bytes is None}
        return [
            {
                "entry_id": result.entry_id,
                "status": result.status,
                "freed_bytes": result.freed_bytes,
                "message": result.message,
                "bytes_verified": result.bytes_verified,
                "estimate_unknown": (
                    result.status == "ok"
                    and result.entry_id in unknown_ids
                    and not result.bytes_verified
                ),
            }
            for result in results
        ]

    async def _provider_update(
        self, providers: set[str], results: list[CleanResult]
    ) -> dict[str, Any]:
        # Polling clients receive the audit only. A UI rescan would delay their outcome.
        if self.polling or not providers or self.refresh_providers is None:
            return {}
        try:
            refresh = await asyncio.to_thread(self.refresh_providers, frozenset(providers))
        except Exception:
            logger.warning("cleanup: failed to refresh affected providers", exc_info=True)
            refresh = {"providers": [], "entries": [], "started_at": None}
        refresh["removed_paths"] = await asyncio.to_thread(self._removed_paths, results)
        return {"provider_refresh": refresh}

    async def _emit_done(
        self,
        results: list[CleanResult],
        free_before: int | None,
        free_after: int | None,
        providers: set[str],
        *,
        cancelled: bool = False,
    ) -> None:
        data = self._done_data(results, free_before, free_after)
        data["persisted"] = self.audit is not None and self.audit.get("persisted", True)
        if cancelled:
            data["cancelled"] = True
        else:
            for result in data["results"]:
                await self._emit({"event": "execute_result", "data": result})
        data.update(await self._provider_update(providers, results))
        await self._emit({"event": "done", "data": data})

    def _removed_paths(self, results: list[CleanResult]) -> list[str]:
        """Drop cached descendants only when a successful cleanup removed their root."""
        successful = {result.entry_id for result in results if result.status == "ok"}
        paths = []
        for entry in self.report.entries:
            if entry.id not in successful or entry.path is None or not entry.path.is_absolute():
                continue
            try:
                entry.path.lstat()
            except FileNotFoundError:
                paths.append(str(entry.path))
            except OSError:
                continue
        return paths

    def _done_data(
        self, results: list[CleanResult], free_before: int | None, free_after: int | None
    ) -> dict[str, Any]:
        """The ``done`` payload: outcomes, the estimate, and what the disk released."""
        estimated = cleanup_audit.estimated_reclaimed_bytes(self.report.entries, results)
        return {
            "results": self._result_payloads(results),
            "estimated_reclaimed_bytes": estimated,
            "bytes_verified": cleanup_audit.all_bytes_verified(results),
            "free_before_bytes": free_before,
            "free_after_bytes": free_after,
            "free_space_lagged": cleanup_audit.free_space_lagged(
                free_before, free_after, estimated
            ),
        }

    async def answer_prompt(self, entry_id: str, choice: Choice) -> bool:
        fut = self._pending_prompts.get(entry_id)
        if fut and not fut.done():
            fut.set_result(choice)
            self.pending = None
            return True
        return False

    async def answer_confirm(self, confirmed: bool) -> bool:
        if self._pending_confirm and not self._pending_confirm.done():
            self._pending_confirm.set_result(confirmed)
            self.pending = None
            return True
        return False

    async def cancel(self) -> None:
        # Cancelling an unstarted task bypasses run() and the route's finally,
        # leaking the registry slot. Repeated requests must not interrupt teardown.
        if self._cancelled:
            return
        self._cancelled = True
        if self._task is not None and self._running:
            self._task.cancel()
        # Unblock any pending awaits with safe defaults so run() can unwind.
        for fut in self._pending_prompts.values():
            if not fut.done():
                fut.set_result("q")
        if self._pending_confirm and not self._pending_confirm.done():
            self._pending_confirm.set_result(False)
