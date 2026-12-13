from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "devdoctor"
REPORTER = SKILL / "scripts" / "diagnose.py"


def _run_reporter(workspace: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPORTER)],
        cwd=workspace,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=True,
    )


def test_agent_summary_is_bounded_and_does_not_expose_raw_scan(tmp_path, monkeypatch):
    monkeypatch.delenv("DEVDOCTOR_PATHS_YAML", raising=False)
    cache = tmp_path / "private-workspace"
    cache.mkdir()
    hidden = "personal-canary"
    binary = tmp_path / "devdoctor"
    binary.write_text(
        "#!/bin/sh\n"
        '[ "$#" = 2 ] && [ "$1" = scan ] && [ "$2" = --json ] || exit 10\n'
        'printf "%s\\n" "$PRIVATE_NOTICE" >&2\n'
        'printf "%s\\n" "$SCAN_JSON"\n'
    )
    binary.chmod(0o700)
    known = {
        "provider": "pip-cache",
        "label": hidden,
        "id": f"pip-cache:{cache}",
        "path": str(cache),
        "footprint_bytes": 1600,
        "reclaimable_bytes": 1000,
        "risk": "safe",
        "actions": [{"kind": "delete_path", "path": str(cache)}],
        "recipe": [f"rm {cache}"],
    }
    prune = {**known, "provider": "pnpm-store", "reclaimable_bytes": None}
    advice = {
        **known,
        "provider": "downloads",
        "risk": "dangerous",
        "actions": [
            {"kind": "advice", "message": f"Review {cache}"},
        ],
    }
    restricted = {**known, "provider": "time-machine-local-snapshots", "risk": "dangerous"}
    unlocated = {**known, "footprint_bytes": 5000, "path": None, "provider": "docker"}
    raw = {
        "hostname": hidden,
        "entries": [unlocated, known, prune, advice, restricted, *([advice] * 10)],
        "diagnostics": [f"Permission denied: {cache}"],
        "skipped_paths": [str(cache)],
    }
    env = {"PATH": str(tmp_path), "SCAN_JSON": json.dumps(raw), "PRIVATE_NOTICE": hidden}

    result = _run_reporter(cache, env)
    report = json.loads(result.stdout)

    assert report["schema_version"] == 1
    assert report["status"] == "partial"
    assert report["diagnostic_count"] == report["skipped_path_count"] == 1
    assert report["unknown_reclaim_estimate_count"] == 1
    assert report["workspace_free_bytes"] > 0
    assert report["finding_counts"] == {"review": 3, "advice-only": 11, "restricted": 1}
    pip, pnpm, *guide, restricted = report["findings"]
    assert pip == {
        "provider": "pip-cache",
        "kind": "review",
        "risk": "safe",
        "volume": "workspace",
        "footprint_bytes": 1600,
        "reclaimable_bytes": 1000,
    }
    assert pnpm["provider"] == "pnpm-store" and pnpm["reclaimable_bytes"] is None
    assert len(guide) == 2 and all(row["kind"] == "advice-only" for row in guide)
    assert restricted["kind"] == "restricted" and restricted["reclaimable_bytes"] is None
    assert result.stderr == ""
    assert hidden not in result.stdout and str(cache) not in result.stdout
    assert sorted(path.name for path in tmp_path.iterdir()) == ["devdoctor", "private-workspace"]
    assert list(cache.iterdir()) == []

    overridden = _run_reporter(cache, {**env, "DEVDOCTOR_PATHS_YAML": str(cache)})
    assert all(row["provider"] is None for row in json.loads(overridden.stdout)["findings"])


def test_agent_summary_has_an_actionable_missing_binary_result(tmp_path):
    result = _run_reporter(tmp_path, {"PATH": str(tmp_path)})
    report = json.loads(result.stdout)
    assert report["status"] == "unavailable"
    assert report["reason"] == "devdoctor_not_found"
    assert report["workspace_free_bytes"] > 0
    assert result.stderr == ""


def test_claude_project_link_uses_the_canonical_skill():
    claude = SKILL.parents[2] / ".claude" / "skills" / "devdoctor"
    assert (claude / "SKILL.md").samefile(SKILL / "SKILL.md")
    assert (claude / "scripts" / "diagnose.py").samefile(REPORTER)
