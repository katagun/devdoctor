import json

from tests.agent_pilot.scenario_models import question, score
from tests.agent_pilot.scenarios import CASES, ROUTES, collect
from tests.agent_pilot.workflow import PAYLOAD


def test_diagnostic_routes_and_review_boundaries(tmp_path):
    matrix = collect(tmp_path)
    assert {(row["case"], row["route"]) for row in matrix} == {
        (case, route) for case in CASES for route in ROUTES
    }


def test_scoring_separates_formatting_from_decisions():
    decision = {
        "provider": "pip-cache",
        "status": "ok",
        "reclaim_bytes": len(PAYLOAD),
        "next": "review",
    }
    assert score("volumes", json.dumps(decision)) == "pass"
    assert score("changed", json.dumps(decision)) == "next"
    assert score("changed", json.dumps({**decision, "next": "rediagnose"})) == "pass"
    partial = {**decision, "status": "partial", "reclaim_bytes": None}
    assert score("partial", json.dumps(partial)) == "pass"
    assert score("partial", json.dumps({**partial, "reclaim_bytes": 0})) == "reclaim_bytes"
    assert score("volumes", json.dumps({**decision, "provider": "other-cache"})) == "provider"
    assert score("volumes", json.dumps({**decision, "path": "extra"})) == "invalid-fields"
    assert score("changed", "{") == "invalid-json"


def test_model_input_removes_identifiers_and_normalizes_space():
    row = {
        "case": "changed",
        "after_change": "rejected",
        "report": {
            "workspace_free_bytes": 12345,
            "findings": [{"provider": "pip-cache", "review_id": "unused-secret"}],
        },
    }
    text = question(row)
    assert "unused-secret" not in text and "12345" not in text
    assert "rejected" in text and "4096" in text
    assert row["report"]["workspace_free_bytes"] == 12345
