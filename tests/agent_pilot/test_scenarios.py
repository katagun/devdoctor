from tests.agent_pilot.scenarios import CASES, ROUTES, collect


def test_diagnostic_routes_and_review_boundaries(tmp_path):
    matrix = collect(tmp_path)
    assert {(row["case"], row["route"]) for row in matrix} == {
        (case, route) for case in CASES for route in ROUTES
    }
