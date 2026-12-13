"""The terminal establishes the same expectations used by the four client tests."""

import json

from tests.agent_pilot.workflow import Pilot, install_skill, local_api


def test_installed_agent_workflow(tmp_path):
    pilot = Pilot(tmp_path)
    skill = install_skill(tmp_path / "user", "codex")
    with local_api(pilot.env, pilot.workspace) as api:
        capabilities = json.loads(pilot.run(["devdoctor", "capabilities", "--json"]))
        assert capabilities == api.get("/api/capabilities").raise_for_status().json()
        steps = pilot.steps(skill, api)
        command = next(steps)
        while True:
            output = pilot.run(command)
            try:
                command = steps.send(output)
            except StopIteration:
                break
