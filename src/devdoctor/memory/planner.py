from __future__ import annotations

from devdoctor.memory.types import (
    MemoryAction,
    MemoryActionRisk,
    MemoryPlan,
    MemoryPlanAction,
    MemoryReport,
    MemorySuggestion,
    MemoryWorkload,
)

_GIB = 1024**3
_DEFAULT_SAFETY_MARGIN_BYTES = 1 * _GIB
_MIN_OS_RESERVE_BYTES = 1 * _GIB
_OS_RESERVE_FRACTION = 0.10
_RISK_ORDER: dict[MemoryActionRisk, int] = {
    "safe": 0,
    "reclaimable": 1,
    "dangerous": 2,
}
_CONFIDENCE_ORDER = {"high": 0, "medium": 1, "low": 2}


def default_safety_margin_bytes() -> int:
    return _DEFAULT_SAFETY_MARGIN_BYTES


def os_reserve_bytes(total_bytes: int) -> int:
    return max(_MIN_OS_RESERVE_BYTES, int(total_bytes * _OS_RESERVE_FRACTION))


def plan_workload(
    report: MemoryReport,
    workload: MemoryWorkload,
    suggestions: list[MemorySuggestion],
    *,
    safety_margin_bytes: int | None = None,
) -> MemoryPlan:
    margin = _DEFAULT_SAFETY_MARGIN_BYTES if safety_margin_bytes is None else safety_margin_bytes
    reserve = os_reserve_bytes(report.system.total_bytes)
    usable = max(0, report.system.available_bytes - reserve - margin)
    # If available memory is already below the reserve, the plan must restore
    # that shortfall too. Clamping usable bytes is only for display.
    deficit = max(0, workload.required_bytes + reserve + margin - report.system.available_bytes)
    selected: list[MemoryPlanAction] = []
    reclaimed = 0
    covered: set[str] = set()
    for suggestion, action in _rank_actions(suggestions):
        if reclaimed >= deficit:
            break
        targets = _targets(report, action)
        if not covered.isdisjoint(targets):
            continue
        covered.update(targets)
        selected.append(
            MemoryPlanAction(
                suggestion_id=suggestion.id,
                action_id=action.id,
                label=action.label,
                estimated_bytes=action.estimated_bytes,
                risk=action.risk,
                confidence=suggestion.confidence,
            )
        )
        reclaimed += action.estimated_bytes or 0
    remaining = max(0, deficit - reclaimed)
    return MemoryPlan(
        workload=workload,
        fits_now=deficit == 0,
        required_bytes=workload.required_bytes,
        available_bytes=report.system.available_bytes,
        os_reserve_bytes=reserve,
        safety_margin_bytes=margin,
        usable_bytes=usable,
        deficit_bytes=deficit,
        planned_reclaim_bytes=reclaimed,
        remaining_deficit_bytes=remaining,
        actions=selected,
    )


def _targets(report: MemoryReport, action: MemoryAction) -> set[str]:
    """A group action and a separate termination can cover the same process."""
    targets = {action.target_id}
    kind = {"electron-apps": "electron", "docker": "docker", "llm": "llm"}.get(action.target_id)
    if kind is not None:
        targets.update(c.id for c in report.consumers if c.kind == kind)
    return targets


def _rank_actions(
    suggestions: list[MemorySuggestion],
) -> list[tuple[MemorySuggestion, MemoryAction]]:
    # A suggestion's RSS is context. Only an action can estimate its own savings.
    actions = [
        (suggestion, action)
        for suggestion in suggestions
        for action in suggestion.actions
        if action.kind != "inspect_browser"
    ]
    actions.sort(
        key=lambda item: (
            _RISK_ORDER[item[1].risk],
            _CONFIDENCE_ORDER[item[0].confidence],
            -(item[1].estimated_bytes or 0),
            item[1].label,
        )
    )
    return actions
