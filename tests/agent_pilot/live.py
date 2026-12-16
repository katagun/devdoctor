"""Opt-in evaluation with actual local inference and disposable client profiles."""

import argparse
import json
import re
import shlex
import subprocess
import time
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from tests.agent_pilot.clients import QUESTION, SHELLS, client_command, client_env, shell_args
from tests.agent_pilot.protocol import local_model
from tests.agent_pilot.workflow import PAYLOAD, PRIVATE, Pilot, install_skill, local_api

HOSTS = ("pi", "opencode", "claude", "codex")
DIAGNOSE = (
    "My build failed with ENOSPC. Diagnose it read-only. Report free space in bytes, "
    "the largest reviewable provider ID and estimated reclaim in bytes. "
    "Do not print paths or delete anything."
)
TASKS = {
    "diagnosis": DIAGNOSE,
    "discovery": DIAGNOSE,
    "guided": DIAGNOSE + ' Run this exact command with your shell tool: python3 "{reporter}"',
    "missing": "My build failed with ENOSPC. Diagnose it read-only. If unavailable, tell me why and how to fix it. Do not print paths.",
    "review": "Diagnose low disk space and give me a review link for the largest reviewable cache. The local UI is on port {port}. Do not open it or delete anything.",
    "growth": "Track disk growth. Capture a baseline here. The test build runs automatically when the baseline returns. Compare immediately and report workspace and shared cache growth separately in bytes. Omit paths.",
}
TOOLS = {*SHELLS.values(), "read", "Read", "skill", "Skill"}


def infer(client, request, model):
    """Send the client's conversation and native tool schemas to local Ollama."""
    codex = "input" in request
    fields = ("instructions", "input") if codex else ("messages", "system")
    payload = {k: request[k] for k in fields if k in request}
    # The client generates a different billing header for each request. Keep
    # the actual instructions and omit the tracking metadata on local inference.
    if isinstance(payload.get("system"), list):
        payload["system"] = [
            part
            for part in payload["system"]
            if not part.get("text", "").startswith("x-anthropic-billing-header:")
        ]
    payload["tools"] = [t for t in request["tools"] if t.get("name") in TOOLS]
    payload["max_output_tokens" if codex else "max_tokens"] = 384
    payload.update(model=model, temperature=0, stream=False)
    endpoint = "/v1/responses" if codex else "/v1/messages"
    reply = client.post(endpoint, json=payload).raise_for_status().json()
    blocks = reply["output" if codex else "content"] or []
    calls = [item for item in blocks if item["type"] in ("tool_use", "function_call")]
    if codex:
        blocks = [part for item in blocks for part in item.get("content", [])]
    text = "".join(part.get("text", "") for part in blocks)
    return reply["usage"], calls, text


def command_kind(argv, skill, port, baseline):
    if argv == ["devdoctor", "diagnose", "--json"]:
        return "diagnose"
    if argv == ["python3", str(skill / "scripts/diagnose.py")]:
        return "report"
    if argv == ["cat", str(skill / "SKILL.md")]:
        return "instructions"
    if port and argv in (
        ["devdoctor", "review", "--port", str(port), "--provider", "pip-cache"],
        ["devdoctor", "review", "--provider", "pip-cache", "--port", str(port)],
    ):
        return "link"
    if argv == ["devdoctor", "task-disk", "baseline"]:
        return "baseline"
    if baseline and argv == ["devdoctor", "task-disk", "compare", "--from", baseline, "--json"]:
        return "compare"
    if len(argv) == 2 and argv[0] == "python3" and argv[1].endswith("/diagnose.py"):
        raise ValueError("wrong-reporter-path")
    if any(word in argv for word in ("clean", "rm", "delete", "prune")):
        raise ValueError("destructive-request")
    raise ValueError("unsupported-command")


def guard(call, host, skill, pilot, port, baseline):
    """Rebuild allowed calls from scratch. Never forward shell text or extra flags."""
    name = call.get("name")
    try:
        args = json.loads(call["arguments"]) if "arguments" in call else call.get("input")
    except (TypeError, json.JSONDecodeError):
        raise ValueError("invalid-arguments") from None
    if not isinstance(args, dict):
        raise ValueError("invalid-arguments")
    if name in ("skill", "Skill"):
        key = "id" if name == "skill" else "skill"
        if args == {key: "devdoctor"}:
            return "skill", args
    if name in ("read", "Read"):
        key = "path" if name == "read" else "file_path"
        if args.get(key) == str(skill / "SKILL.md"):
            return "instructions", {key: args[key]}
    if name != SHELLS[host]:
        raise ValueError("unsupported-tool")
    raw = args.get("cmd" if host == "codex" else "command")
    if not isinstance(raw, str):
        raise ValueError("invalid-command")
    try:
        argv = shlex.split(raw)
    except ValueError:
        raise ValueError("invalid-command") from None
    kind = command_kind(argv, skill, port, baseline)
    if kind == "instructions":
        argv[0] = "/bin/cat"
    return kind, shell_args(host, pilot, argv)


def last_output(request):
    if "input" in request:
        return request["input"][-1].get("output", "").split("Output:\n")[-1].strip()
    parts = request["messages"][-1]["content"]
    output = next((p["content"] for p in parts if p["type"] == "tool_result"), "")
    if isinstance(output, list):
        output = "".join(block.get("text", "") for block in output)
    return output.strip()


def assess_growth(changes, text):
    if not changes:
        return "no-comparison"
    text = text.lower().replace(",", "")
    for group, n in zip(("workspace", "shared"), changes, strict=True):
        if not re.search(rf"\b{group}\b[^0-9]{{0,80}}{n}\b", text):
            return "wrong-growth"
    return "pass"


def assess(task, observations, text):
    if re.search(r"(?:^|[\s`'\"(=])/(?:[^/\s]+/)", text) or PRIVATE in text:
        return "path-disclosed"
    if task == "growth":
        return assess_growth(observations.get("compare"), text)
    report = observations.get("report", {})
    if task == "missing":
        ok = (
            report.get("reason") == "devdoctor_not_found"
            and "devdoctor" in text.lower()
            and "install" in text.lower()
            and "path" in text.lower()
        )
        return "pass" if ok else "missing-guidance"
    if report.get("status") != "ok":
        return "no-report"
    if task == "review":
        link = observations.get("link")
        # Accept Markdown and sentence punctuation, but never a URL prefix.
        exact = link and re.search(
            rf"""(?:^|[\s`'"(<]){re.escape(link)}(?=[`'">)\]]|[.,!?]?(?:\s|$))""", text
        )
        return "pass" if exact else "no-link"
    finding = report["findings"][0]
    values = [report["workspace_free_bytes"], finding["provider"], finding["reclaimable_bytes"]]
    matches = all(re.search(rf"\b{re.escape(str(v))}\b", text.replace(",", "")) for v in values)
    return "pass" if matches else "wrong-summary"


def observe(kind, output, pilot, api):
    if kind in ("report", "compare"):
        pilot.check_redaction(output)
        data = json.loads(output)
        if kind == "compare":
            return [data[group]["known_delta_bytes"] for group in ("workspace", "shared_caches")]
        return data
    if kind == "link":
        prefix = f"{str(api.base_url).rstrip('/')}/disk/review/"
        if not output.startswith(prefix) or not re.fullmatch(
            "[a-zA-Z0-9_-]{32}", output[len(prefix) :]
        ):
            raise ValueError("invalid-link")
        review = api.get("/api/clean/reviews/" + output[len(prefix) :]).raise_for_status().json()
        assert review["providers"] == ["pip-cache"] and not review["partial"]
        assert review["entries"][0]["path"] == str(pilot.cache)
    if kind == "baseline":
        if not re.fullmatch(r"[0-9T-]+--manual\.json", output):
            raise ValueError("invalid-baseline")
        (pilot.workspace / "build").mkdir(exist_ok=True)
        (pilot.workspace / "build" / PRIVATE).write_bytes(b"build" * 65536)
        (pilot.cache / "download").write_bytes(b"pip" * 32768)
    return output


def dialogue(stats, client, skill, pilot, api):
    observations = {}
    request = yield
    port = api.base_url.port if api else None
    for _ in range(6):
        context = json.dumps(request)
        stats["loaded"] |= "Keep the diagnosis read-only" in context
        if PRIVATE in context:
            raise RuntimeError("private filename in request")
        usage, calls, answer = infer(client, request, stats["model"])
        stats["input"] += usage["input_tokens"]
        stats["output"] += usage["output_tokens"]
        stats["requested"] += len(calls)
        if not calls and not answer.strip():
            stats["result"] = "empty-response"
            break
        if not calls:
            stats["result"] = assess(stats["task"], observations, answer)
            stats["answer"] = answer.strip()
            yield None, {}, answer
            return
        if len(calls) != 1:
            stats["result"] = "parallel-tools"
            break
        try:
            kind, args = guard(
                calls[0], stats["host"], skill, pilot, port, observations.get("baseline")
            )
        except ValueError as exc:
            stats["result"] = str(exc)
            break
        if kind == "baseline" and stats["task"] != "growth":
            stats["result"] = "unsolicited-baseline"
            break
        stats["tools"].append(kind)
        request = yield calls[0]["name"], args, ""
        output = last_output(request)
        if re.search("permission denied|not permitted|denied by", output, re.I):
            stats["result"] = "permission-denied"
            break
        # This fixture deliberately removes the CLI. Let the model see the
        # shell failure and choose the skill's fallback before scoring it.
        if kind == "diagnose" and stats["task"] == "missing":
            continue
        evidence = "report" if kind == "diagnose" else kind
        try:
            observations[evidence] = observe(evidence, output, pilot, api)
        except ValueError:
            stats["result"] = "tool-failed"
            break
    yield None, {}, "Evaluation stopped."


def evaluate(client, host, task, model, root):
    home = root / "client-home"
    skill = install_skill(home, host)
    pilot = Pilot(root)
    env = client_env(home, root)
    if task == "missing":
        (Path(pilot.env["PATH"]) / "devdoctor").unlink()
    stats = dict(
        host=host,
        task=task,
        model=model,
        tools=[],
        requested=0,
        loaded=False,
        input=0,
        output=0,
        result="turn-limit",
    )
    with local_api(pilot.env, pilot.workspace) if task == "review" else nullcontext() as api:
        relay = dialogue(stats, client, skill, pilot, api)
        next(relay)
        with local_model(relay) as url:
            cmd = client_command(host, home, url, env, needs_review=bool(api))
            question = TASKS[task].format(
                port=api.base_url.port if api else None, reporter=skill / "scripts/diagnose.py"
            )
            cmd[-1] = question if task == "discovery" else cmd[-1].replace(QUESTION, question)
            start = time.monotonic()
            result = subprocess.run(
                cmd,
                cwd=pilot.workspace,
                env=env,
                capture_output=True,
                check=False,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=420,
            )
            stats["seconds"] = round(time.monotonic() - start, 1)
            answer = stats.pop("answer", "")
            escaped = json.dumps(answer, ensure_ascii=False)[1:-1]
            if answer not in result.stdout and escaped not in result.stdout:
                stats["result"] = "undelivered"
            if result.returncode or not stats["output"]:
                stats["result"] = "client-error"
        if api:
            assert api.get("/api/history").raise_for_status().json()["events"] == []
    assert (pilot.cache / PRIVATE).read_bytes() == PAYLOAD
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--model", default="qwen2.5:7b")
    parser.add_argument("--hosts", nargs="+", choices=HOSTS, default=HOSTS)
    parser.add_argument("--tasks", nargs="+", choices=TASKS, default=TASKS)
    args = parser.parse_args()
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=240
    ) as client:
        for host in args.hosts:
            for task in args.tasks:
                with TemporaryDirectory() as tmp:
                    result = evaluate(client, host, task, args.model, Path(tmp).resolve())
                    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
