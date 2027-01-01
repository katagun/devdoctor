from __future__ import annotations

import logging
import sqlite3
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from devdoctor.contracts import (
    MemoryActionExecuteRequest,
    MemoryActionExecuteResultInfo,
    MemoryConsumerInfo,
    MemoryHistoryInfo,
    MemoryObservationMetaInfo,
    MemoryPlanInfo,
    MemoryPlanRequest,
    MemoryProviderInfo,
    MemoryProviderTotalInfo,
    MemoryReportInfo,
    MemorySnapshotCreate,
    MemorySnapshotDiffInfo,
    MemorySnapshotInfo,
    MemorySnapshotMetaInfo,
    MemorySourceInfo,
    MemorySuggestionInfo,
    MemoryWorkloadInfo,
    SystemMemoryInfo,
)
from devdoctor.memory.actions import MemoryActionResult, execute_memory_action
from devdoctor.memory.advisor import advise
from devdoctor.memory.discovery import scan_memory
from devdoctor.memory.planner import plan_workload
from devdoctor.memory.providers import (
    list_memory_providers,
    memory_provider_catalog,
    memory_provider_ids,
)
from devdoctor.memory.sources import list_memory_sources
from devdoctor.memory.types import (
    MemoryConsumer,
    MemoryReport,
    MemorySuggestion,
    MemoryWorkload,
)
from devdoctor.memory.workloads import WORKLOAD_PRESETS, get_workload
from devdoctor.ports import Shell
from devdoctor.storage.base import (
    MemorySnapshotMeta,
    StorageBackend,
    StoredMemorySnapshot,
)


@dataclass(frozen=True)
class MemoryContext:
    shell: Shell
    storage: StorageBackend


class MemoryRequestError(ValueError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code


logger = logging.getLogger(__name__)

_MEMORY_OBSERVATION_RETENTION = 2_000


def memory(
    context: MemoryContext,
    record: bool = True,
    record_min_interval_ms: int | None = 10_000,
    provider: str | None = None,
) -> MemoryReportInfo:
    provider_ids = _parse_memory_provider_query(provider)
    report = scan_memory(context.shell, provider_ids=provider_ids)
    suggestions = advise(report)
    if record:
        storage = context.storage
        try:
            if _should_record_memory(storage, report, record_min_interval_ms):
                storage.write_memory_observation(report, suggestions)
                storage.prune_memory_observations(keep=_MEMORY_OBSERVATION_RETENTION)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("memory: failed to persist observation: %s", exc)
    return _report_to_info(report, suggestions, provider_ids=provider_ids)


def memory_history(
    context: MemoryContext,
    limit: int = 200,
) -> MemoryHistoryInfo:
    return MemoryHistoryInfo(
        observations=[
            MemoryObservationMetaInfo.model_validate(meta, from_attributes=True)
            for meta in context.storage.list_memory_observations(limit=limit)
        ]
    )


def list_memory_snapshots(
    context: MemoryContext,
    limit: int | None = None,
) -> list[MemorySnapshotMetaInfo]:
    return [
        MemorySnapshotMetaInfo.model_validate(meta, from_attributes=True)
        for meta in context.storage.list_memory_snapshots(limit=limit)
    ]


def create_memory_snapshot(
    body: MemorySnapshotCreate,
    context: MemoryContext,
    provider: str | None = None,
) -> MemorySnapshotMetaInfo:
    provider_ids = _parse_memory_provider_query(provider)
    report = scan_memory(context.shell, provider_ids=provider_ids)
    suggestions = advise(report)
    meta = context.storage.create_memory_snapshot(report, suggestions, note=body.note)
    return MemorySnapshotMetaInfo.model_validate(meta, from_attributes=True)


def diff_memory_snapshots(from_: str, to_: str, context: MemoryContext) -> MemorySnapshotDiffInfo:
    storage = context.storage
    try:
        before = storage.load_memory_snapshot(from_)
        after = storage.load_memory_snapshot(to_)
    except FileNotFoundError as exc:
        raise MemoryRequestError(status_code=404, detail="memory snapshot not found") from exc
    return _memory_snapshot_diff(before, after)


def get_memory_snapshot(name: str, context: MemoryContext) -> MemorySnapshotInfo:
    try:
        stored = context.storage.load_memory_snapshot(name)
    except FileNotFoundError as exc:
        raise MemoryRequestError(status_code=404, detail="memory snapshot not found") from exc
    return MemorySnapshotInfo(
        name=stored.name,
        created_at=stored.created_at,
        note=stored.note,
        report=_report_to_info(stored.report, stored.suggestions),
    )


def memory_sources(context: MemoryContext) -> list[MemorySourceInfo]:
    return [
        MemorySourceInfo.model_validate(source, from_attributes=True)
        for source in list_memory_sources(context.shell)
    ]


def memory_providers(context: MemoryContext) -> list[MemoryProviderInfo]:
    return [
        MemoryProviderInfo.model_validate(provider, from_attributes=True)
        for provider in list_memory_providers(context.shell)
    ]


def memory_workloads() -> list[MemoryWorkloadInfo]:
    return [
        MemoryWorkloadInfo.model_validate(workload, from_attributes=True)
        for workload in WORKLOAD_PRESETS
    ]


def memory_plan(body: MemoryPlanRequest, context: MemoryContext) -> MemoryPlanInfo:
    workload = _resolve_workload(body)
    provider_ids = _validate_memory_provider_ids(body.providers)
    report = scan_memory(context.shell, provider_ids=provider_ids)
    if report.system.pressure == "unknown":
        raise MemoryRequestError(
            status_code=503, detail="Cannot plan without a current memory availability reading."
        )
    suggestions = advise(report)
    plan = plan_workload(
        report,
        workload,
        suggestions,
        safety_margin_bytes=body.safety_margin_bytes,
    )
    return MemoryPlanInfo.model_validate(plan, from_attributes=True)


def memory_action(
    body: MemoryActionExecuteRequest,
    context: MemoryContext,
) -> MemoryActionExecuteResultInfo:
    try:
        result = execute_memory_action(
            context.shell,
            action_id=body.id,
            kind=body.kind,
            target_id=body.target_id,
            confirmed=body.confirmed,
            expected_name=body.process_name,
        )
    except (OSError, subprocess.TimeoutExpired):
        # A multi-command action may already have changed state.
        result = MemoryActionResult(
            action_id=body.id,
            status="error",
            message="Could not confirm the action outcome. Check current state before retrying.",
        )
    if body.confirmed:
        try:
            context.storage.append_audit_event(
                {
                    "type": "memory_action",
                    "action_id": body.id,
                    "action_kind": body.kind,
                    "target_id": body.target_id,
                    "label": body.label or body.id,
                    "estimated_bytes": body.estimated_bytes,
                    "risk": body.risk,
                    "status": result.status,
                    "message": result.message,
                }
            )
        except (OSError, sqlite3.Error) as exc:
            # The action already ran. Preserve its outcome so a caller does not retry it.
            logger.warning("memory: failed to append action audit event: %s", exc)
    return MemoryActionExecuteResultInfo.model_validate(result, from_attributes=True)


def _report_to_info(
    report: MemoryReport,
    suggestions: list[MemorySuggestion],
    provider_ids: frozenset[str] | None = None,
) -> MemoryReportInfo:
    return MemoryReportInfo(
        unavailable_probes=report.unavailable_probes,
        scanned_at=report.scanned_at.isoformat(),
        hostname=report.hostname,
        platform=report.platform,
        system=SystemMemoryInfo.model_validate(report.system, from_attributes=True),
        consumers=[
            MemoryConsumerInfo.model_validate(c, from_attributes=True) for c in report.consumers
        ],
        provider_totals=_provider_totals_to_info(report, provider_ids),
        suggestions=[
            MemorySuggestionInfo.model_validate(s, from_attributes=True) for s in suggestions
        ],
    )


def _parse_memory_provider_query(provider: str | None) -> frozenset[str] | None:
    if provider is None:
        return None
    return _validate_memory_provider_ids(provider.split(","))


def _validate_memory_provider_ids(provider_ids: Iterable[str] | None) -> frozenset[str] | None:
    if provider_ids is None:
        return None
    selected = frozenset(provider_id.strip() for provider_id in provider_ids if provider_id.strip())
    unknown = selected - memory_provider_ids()
    if unknown:
        raise MemoryRequestError(
            status_code=422,
            detail=f"unknown memory provider: {', '.join(sorted(unknown))}",
        )
    return selected


def _should_record_memory(
    storage: StorageBackend,
    report: MemoryReport,
    min_interval_ms: int | None,
) -> bool:
    previous = storage.latest_memory_observation()
    if previous is None:
        return True
    if previous.pressure != report.system.pressure:
        return True
    if min_interval_ms is None or min_interval_ms <= 0:
        return True
    try:
        previous_at = datetime.fromisoformat(previous.scanned_at)
    except ValueError:
        return True
    age_ms = (report.scanned_at.timestamp() - previous_at.timestamp()) * 1000
    return age_ms >= min_interval_ms


def _provider_totals_to_info(
    report: MemoryReport,
    provider_ids: frozenset[str] | None,
) -> list[MemoryProviderTotalInfo]:
    selected = None if provider_ids is None else set(provider_ids)
    totals: dict[str, int] = {}
    counts: dict[str, int] = {}
    providers = memory_provider_catalog()
    for provider in providers:
        totals[provider.id] = 0
        counts[provider.id] = 0
    for consumer in report.consumers:
        for provider in providers:
            if consumer.kind in provider.consumer_kinds:
                totals[provider.id] += consumer.rss_bytes
                counts[provider.id] += 1
                break
    return [
        MemoryProviderTotalInfo(
            id=provider.id,
            name=provider.name,
            kind=provider.kind,
            selected=selected is None or provider.id in selected,
            rss_bytes=totals[provider.id],
            consumer_count=counts[provider.id],
        )
        for provider in providers
    ]


def _resolve_workload(body: MemoryPlanRequest) -> MemoryWorkload:
    if body.workload_id:
        workload = get_workload(body.workload_id)
        if workload is None:
            raise MemoryRequestError(status_code=404, detail="unknown workload")
        return workload
    if body.custom_required_bytes is None:
        raise MemoryRequestError(
            status_code=422, detail="workload_id or custom_required_bytes required"
        )
    return MemoryWorkload(
        id="custom",
        label=body.custom_label.strip() if body.custom_label else "Custom workload",
        kind="custom",
        required_bytes=body.custom_required_bytes,
        description="User-entered workload estimate.",
    )


def _memory_snapshot_diff(
    before: StoredMemorySnapshot,
    after: StoredMemorySnapshot,
) -> MemorySnapshotDiffInfo:
    before_meta = MemorySnapshotMetaInfo.model_validate(
        _stored_snapshot_meta(before), from_attributes=True
    )
    after_meta = MemorySnapshotMetaInfo.model_validate(
        _stored_snapshot_meta(after), from_attributes=True
    )
    before_swap = before.report.system.swap_used_bytes
    after_swap = after.report.system.swap_used_bytes
    before_compressed = before.report.system.compressed_bytes
    after_compressed = after.report.system.compressed_bytes
    before_suggestions = {s.id for s in before.suggestions}
    after_suggestions = {s.id for s in after.suggestions}
    return MemorySnapshotDiffInfo(
        before=before_meta,
        after=after_meta,
        available_delta_bytes=after.report.system.available_bytes
        - before.report.system.available_bytes,
        used_delta_bytes=after.report.system.used_bytes - before.report.system.used_bytes,
        swap_delta_bytes=None
        if before_swap is None or after_swap is None
        else after_swap - before_swap,
        compressed_delta_bytes=None
        if before_compressed is None or after_compressed is None
        else after_compressed - before_compressed,
        top_consumer_deltas=_consumer_deltas(before.report, after.report),
        added_suggestion_ids=sorted(after_suggestions - before_suggestions),
        removed_suggestion_ids=sorted(before_suggestions - after_suggestions),
    )


def _stored_snapshot_meta(stored: StoredMemorySnapshot) -> MemorySnapshotMeta:
    top = max(stored.report.consumers, key=lambda c: c.rss_bytes, default=None)
    return MemorySnapshotMeta(
        name=stored.name,
        created_at=stored.created_at,
        scanned_at=stored.report.scanned_at.isoformat(),
        note=stored.note,
        pressure=stored.report.system.pressure,
        total_bytes=stored.report.system.total_bytes,
        available_bytes=stored.report.system.available_bytes,
        used_bytes=stored.report.system.used_bytes,
        top_consumer_name=top.name if top else None,
        top_consumer_kind=top.kind if top else None,
        top_consumer_rss_bytes=top.rss_bytes if top else None,
    )


def _consumer_deltas(before: MemoryReport, after: MemoryReport) -> list[dict[str, object]]:
    before_by_key = {_consumer_key(c): c for c in before.consumers}
    after_by_key = {_consumer_key(c): c for c in after.consumers}
    rows: list[dict[str, object]] = []
    for key in sorted(set(before_by_key) | set(after_by_key)):
        before_consumer = before_by_key.get(key)
        after_consumer = after_by_key.get(key)
        before_bytes = before_consumer.rss_bytes if before_consumer else 0
        after_bytes = after_consumer.rss_bytes if after_consumer else 0
        sample = after_consumer or before_by_key[key]
        delta = after_bytes - before_bytes
        if delta == 0:
            continue
        rows.append(
            {
                "id": key,
                "name": sample.name,
                "kind": sample.kind,
                "before_rss_bytes": before_bytes,
                "after_rss_bytes": after_bytes,
                "delta_rss_bytes": delta,
            }
        )
    rows.sort(key=lambda row: abs(cast(int, row["delta_rss_bytes"])), reverse=True)
    return rows[:10]


def _consumer_key(consumer: MemoryConsumer) -> str:
    if consumer.pid is not None:
        return f"pid:{consumer.pid}:{consumer.name}"
    return f"{consumer.kind}:{consumer.name}"
