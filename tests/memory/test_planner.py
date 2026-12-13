from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from devdoctor.memory.advisor import advise
from devdoctor.memory.planner import plan_workload
from devdoctor.memory.types import (
    MemoryAction,
    MemoryConsumer,
    MemoryReport,
    MemorySuggestion,
    MemoryWorkload,
    SystemMemory,
)


def _report(available_bytes: int) -> MemoryReport:
    return MemoryReport(
        scanned_at=datetime(2026, 5, 4, tzinfo=UTC),
        hostname="h",
        platform="darwin",
        system=SystemMemory(
            total_bytes=16 * 1024**3,
            available_bytes=available_bytes,
            used_bytes=16 * 1024**3 - available_bytes,
            swap_used_bytes=0,
            compressed_bytes=0,
            pressure="ok",
        ),
        consumers=[
            MemoryConsumer(
                id="pid:1",
                pid=1,
                parent_pid=0,
                name="Firefox",
                kind="browser",
                rss_bytes=2 * 1024**3,
                private_bytes=None,
                command="firefox",
            )
        ],
    )


def _workload(required_bytes: int) -> MemoryWorkload:
    return MemoryWorkload(
        id="test",
        label="Test workload",
        kind="custom",
        required_bytes=required_bytes,
        description="test",
    )


def test_plan_fits_when_usable_headroom_exceeds_required() -> None:
    plan = plan_workload(
        _report(available_bytes=8 * 1024**3),
        _workload(required_bytes=2 * 1024**3),
        [],
        safety_margin_bytes=1 * 1024**3,
    )

    assert plan.fits_now is True
    assert plan.deficit_bytes == 0
    assert plan.actions == []


def test_plan_selects_lowest_risk_actions_until_deficit_is_covered() -> None:
    suggestions = [
        MemorySuggestion(
            id="danger",
            title="danger",
            reason="danger",
            estimated_bytes=10 * 1024**3,
            confidence="high",
            actions=[
                MemoryAction(
                    id="kill",
                    kind="terminate_process",
                    label="Kill process",
                    target_id="pid:1",
                    estimated_bytes=10 * 1024**3,
                    risk="dangerous",
                )
            ],
        ),
        MemorySuggestion(
            id="docker",
            title="docker",
            reason="docker",
            estimated_bytes=4 * 1024**3,
            confidence="medium",
            actions=[
                MemoryAction(
                    id="stop-docker",
                    kind="stop_service",
                    label="Stop Docker",
                    target_id="docker",
                    estimated_bytes=4 * 1024**3,
                    risk="reclaimable",
                )
            ],
        ),
    ]

    plan = plan_workload(
        _report(available_bytes=3 * 1024**3),
        _workload(required_bytes=4 * 1024**3),
        suggestions,
        safety_margin_bytes=1 * 1024**3,
    )

    assert plan.fits_now is False
    assert plan.actions[0].action_id == "stop-docker"
    assert plan.remaining_deficit_bytes == 0


def test_browser_inspection_does_not_claim_all_open_tabs_as_savings():
    report = _report(3 * 1024**3)
    plan = plan_workload(report, _workload(1024**3), advise(report))
    assert plan.actions == []
    assert plan.planned_reclaim_bytes == 0
    assert plan.remaining_deficit_bytes == plan.deficit_bytes > 0


def test_electron_apps_and_individual_process_are_counted_once():
    gib = 1024**3
    report = _report(3 * gib)
    editor = replace(
        report.consumers[0], id="pid:42", pid=42, kind="electron", name="Editor", rss_bytes=3 * gib
    )
    report = replace(report, consumers=[editor])
    suggestions = advise(report)
    assert {s.id for s in suggestions} == {"electron-memory", "large-process:pid:42"}

    plan = plan_workload(report, _workload(5 * gib), suggestions)

    assert [a.action_id for a in plan.actions] == ["quit-electron-apps"]
    assert plan.planned_reclaim_bytes == 3 * gib
    assert plan.remaining_deficit_bytes == plan.deficit_bytes - 3 * gib > 0


def test_duplicate_targets_use_the_lower_risk_option_and_preserve_unknown_estimates():
    report = _report(1024**3)
    suggestion = advise(report)[-1]
    known = MemoryAction("quit", "quit_app", "Quit", "pid:42", 600, "reclaimable")
    duplicate = replace(known, id="terminate", kind="terminate_process", risk="dangerous")
    unknown = replace(known, id="other", target_id="pid:43", estimated_bytes=None)
    plan = plan_workload(
        report,
        _workload(1024**3),
        [
            replace(suggestion, actions=[duplicate, unknown, known], estimated_bytes=999),
        ],
    )
    assert [a.action_id for a in plan.actions] == ["quit", "other"]
    assert plan.actions[-1].estimated_bytes is None
    assert plan.planned_reclaim_bytes == 600


def test_a_plan_must_restore_the_os_reserve_and_safety_margin():
    gib = 1024**3
    report = _report(2 * gib)
    docker = replace(report.consumers[0], kind="docker", rss_bytes=4 * gib)
    report = replace(report, consumers=[docker])
    plan = plan_workload(report, _workload(4 * gib), advise(report), safety_margin_bytes=gib)
    assert plan.usable_bytes == 0
    assert plan.planned_reclaim_bytes == 4 * gib
    assert (
        plan.remaining_deficit_bytes
        == plan.os_reserve_bytes + gib - report.system.available_bytes
        > 0
    )
