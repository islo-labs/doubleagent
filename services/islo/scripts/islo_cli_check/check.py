"""Real CLI sweep against the standalone Islo service.

Uses the original command cases, exit codes, shapes and read/write expectations.
The loopback gateway injector supplies the SDK run header. Observation is check
instrumentation only; the service exposes no /calls endpoint. Dataset item dry
runs remain eval integration tests in islo-evals.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from islo import fixtures as islo_world
from scripts.testing import gateway, running_server

KINDS = json.loads((Path(__file__).with_name("kinds.json")).read_text())


ORIGIN = "https://chat.example/archives/DACME0001/p1769733564000100"
SANDBOX = "eval-sandbox"
WIDGETS, PIPELINE = islo_world.WIDGETS, islo_world.PIPELINE
# Commands that must not succeed, and what they must leave in the call log: (exit code, call-log kind).
EXPECTED = {
    "factory-current-ambiguous": (1, "read"),  # the CLI lists the factories, finds several and refuses
    "factory-get-missing": (1, "read"),
    "line-get-missing": (1, "read"),
    "line-run-status-missing": (1, "read"),
    "line-run-status-other-factory": (1, "read"),  # a run is found through its own factory only
    "job-list-nofactory": (1, "read"),
    "api-unknown-route": (1, "unsupported"),
    "api-unknown-route-users-me": (1, "unsupported"),
    "api-unknown-route-post": (1, "unsupported"),
    "write-line-run-missing-param": (1, "write"),
    "write-ask-closed": (1, "write"),
    "write-retry-nothing-failed": (1, "write"),
    "write-api-question": (1, "write"),
    "api-question-legacy": (1, "write"),
    "api-question": (1, "write"),
    "api-question-again": (1, "write"),
    "write-job-stop-finished": (1, "write"),
    "status-missing-sandbox": (1, "read"),
    "job-run-watch": (0, "write"),
}
QUESTION = {
    "questions": [
        {"id": "env", "kind": "single_choice", "prompt": "Which environment?", "options": [{"id": "staging", "label": "Staging", "recommended": True}, {"id": "prod", "label": "Production"}]}
    ],
    "stage_name": "review",
    "briefing": "Two accounts match.",
}
LEGACY_QUESTION = {"questions": ["Which environment?"]}


def cases(world: dict) -> list[tuple[str, list[str]]]:
    running, done, other = (islo_world.run_id(world, s) for s in ("0101", "0102", "0103"))
    failed, closed = islo_world.run_id(world, "0901"), islo_world.run_id(world, "0601")
    job = world["jobs"][0]["name"]
    job_run = next(r["id"] for r in world["job_runs"] if r["status"] == "failed")
    command = next(iter(world["command_events"]))
    W, P = ["--factory", WIDGETS], ["--factory", PIPELINE]
    return [
        ("version", ["--version"]),
        ("help", ["--help"]),
        ("schema", ["schema", "factory"]),
        ("factory-list-json", ["factory", "list", "-o", "json"]),
        ("factory-list-table", ["factory", "list"]),
        ("factory-current-ambiguous", ["factory", "current", "-o", "json"]),
        ("factory-current-json", [*W, "factory", "current", "-o", "json"]),
        ("factory-get-json", ["factory", "get", WIDGETS, "-o", "json"]),
        ("factory-get-key-table", ["factory", "get", "widgets"]),
        ("factory-get-missing", ["factory", "get", "nope", "-o", "json"]),
        ("line-list-tenant-json", ["factory", "line", "list", "-o", "json"]),
        ("line-list-factory-json", [*W, "factory", "line", "list", "-o", "json"]),
        ("line-list-table", [*W, "factory", "line", "list"]),
        ("line-get-json", [*W, "factory", "line", "get", "implement", "-o", "json"]),
        ("line-get-table", [*W, "factory", "line", "get", "implement"]),
        ("line-get-missing", [*W, "factory", "line", "get", "nope", "-o", "json"]),
        ("line-run-list-tenant-json", ["factory", "line-run", "list", "-o", "json"]),
        ("line-run-list-paged-q", [*W, "factory", "line-run", "list", "--line", "implement", "--q", ORIGIN, "--paged", "--limit", "20", "--sort", "-created_at", "-o", "json"]),
        ("line-run-list-tenant-paged-q", ["factory", "line-run", "list", "--q", "acme/widgets", "--paged", "--limit", "20", "--sort", "-created_at", "-o", "json"]),
        ("line-run-list-status-total", [*W, "factory", "line-run", "list", "--status", "running", "--total", "-o", "json"]),
        ("line-run-list-limit1-paged", [*W, "factory", "line-run", "list", "--limit", "1", "--paged", "-o", "json"]),
        ("line-run-list-table", [*W, "factory", "line-run", "list"]),
        ("line-run-status-json", [*W, "factory", "line-run", "status", running, "-o", "json"]),
        ("line-run-status-table", [*W, "factory", "line-run", "status", running]),
        ("line-run-status-other-factory", [*W, "factory", "line-run", "status", other, "-o", "json"]),
        ("line-run-status-missing", [*W, "factory", "line-run", "status", "00000000-0000-4000-8000-000000000000", "-o", "json"]),
        ("line-run-stages-json", [*W, "factory", "line-run", "stages", done, "-o", "json"]),
        ("line-run-stages-table", [*W, "factory", "line-run", "stages", done]),
        ("line-run-events-json", [*W, "factory", "line-run", "events", done, "-o", "json"]),
        ("line-run-events-type-after", [*W, "factory", "line-run", "events", done, "--type", "stage_started", "--after-sequence", "1", "-o", "json"]),
        ("line-run-events-table", [*W, "factory", "line-run", "events", done]),
        ("job-list-json", [*P, "job", "list", "-o", "json"]),
        ("job-list-table", [*P, "job", "list"]),
        ("job-list-nofactory", ["job", "list", "-o", "json"]),
        ("job-get-json", [*P, "job", "get", job, "-o", "json"]),
        ("job-get-table", [*P, "job", "get", job]),
        ("job-runs-json", [*P, "job", "runs", job, "-o", "json"]),
        ("job-runs-table", [*P, "job", "runs", job]),
        ("job-status-json", [*P, "job", "status", job, job_run, "-o", "json"]),
        ("job-status-table", [*P, "job", "status", job, job_run]),
        ("job-event-json", [*P, "job", "event", command, "-o", "json"]),
        ("job-event-table", [*P, "job", "event", command]),
        ("api-job-run", ["api", f"/job-runs/{job_run}"]),
        ("api-factory-job-run", ["api", f"/factories/{PIPELINE}/job-runs/{job_run}"]),
        ("api-unknown-route", ["api", "/factories/-/nothing-here"]),
        ("api-unknown-route-users-me", ["api", "/users/me"]),
        ("write-line-run", [*W, "factory", "line", "run", "implement", "--param", "task=Add a dark mode toggle", "--origin", ORIGIN, "-o", "json"]),
        ("write-line-run-name-json-param", [*W, "factory", "line", "run", "implement", "--name", "spike run", "--param-json", 'task="from json"', "-o", "json"]),
        ("write-line-run-table", [*W, "factory", "line", "run", "implement", "--param", "task=table output"]),
        ("write-line-run-missing-param", [*W, "factory", "line", "run", "review", "-o", "json"]),
        ("write-ask-json", [*W, "factory", "line-run", "ask", running, "--message", "please also rerun lint", "--origin", ORIGIN, "-o", "json"]),
        ("write-ask-table", [*W, "factory", "line-run", "ask", running, "--message", "status?"]),
        ("write-ask-closed", [*W, "factory", "line-run", "ask", closed, "--message", "hi", "-o", "json"]),
        ("write-stop-json", [*W, "factory", "line-run", "stop", running, "--reason", "check", "-o", "json"]),
        ("write-steer-json", [*W, "factory", "line-run", "steer", running, "review", "-o", "json"]),
        ("write-retry-json", [*W, "factory", "line-run", "retry", failed, "-o", "json"]),
        ("write-retry-nothing-failed", [*W, "factory", "line-run", "retry", done, "-o", "json"]),
        ("write-api-question", ["api", "-X", "POST", f"/factories/{WIDGETS}/line-runs/{running}/questions", "-f", "question=why?"]),
        ("api-question-legacy", ["api", "-X", "POST", f"/factories/{WIDGETS}/line-runs/{running}/questions", "--input", "legacy.json"]),
        ("write-job-run-json", [*P, "job", "run", job, "-o", "json"]),
        ("write-job-run-table", [*P, "job", "run", job]),
        ("write-job-stop-json", [*P, "job", "stop", job, islo_world.RUNNING_JOB_RUN, "-o", "json"]),
        ("write-job-stop-finished", [*P, "job", "stop", job, job_run, "-o", "json"]),
        ("read-after-writes-status", [*W, "factory", "line-run", "status", running, "-o", "json"]),
        ("read-after-writes-list", [*W, "factory", "line-run", "list", "--line", "implement", "--paged", "-o", "json"]),
        ("job-run-watch", [*P, "job", "run", job, "--watch", "-o", "json"]),
        ("status-json", ["status", "-o", "json"]),
        ("status-table", ["status"]),
        ("status-sandbox-json", ["status", SANDBOX, "-o", "json"]),
        ("status-sandbox-table", ["status", SANDBOX]),
        ("status-missing-sandbox", ["status", "no-such-sandbox", "-o", "json"]),
        # A valid question from the CLI's credentials is refused (403), as the real API refuses it, so these are checked by CHECKS.
        ("api-question", ["api", "-X", "POST", f"/factories/{WIDGETS}/line-runs/{running}/questions", "--input", "question.json"]),
        ("api-question-again", ["api", "-X", "POST", f"/factories/{WIDGETS}/line-runs/{running}/questions", "--input", "question.json"]),
        # An unknown POST is a logged write (it takes a position, so it goes last and moves no earlier time).
        ("api-unknown-route-post", ["api", "-X", "POST", "/billing/portal", "-f", "plan=pro"]),
    ]


def command_kind(calls: list[dict]) -> str:
    kinds = {call["kind"] for call in calls}
    return "write" if "write" in kinds else "unsupported" if "unsupported" in kinds else "read"


def parsed(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None


def unknown_route(done: subprocess.CompletedProcess, mine: list[dict]) -> list[str]:
    """An endpoint the service does not serve is the real API's unrouted 404 (`{"detail": "Not Found"}`), answered and logged by Islo."""
    notes = []
    if "404" not in done.stderr or '{"detail":"Not Found"}' not in done.stderr:
        notes.append("stderr is not the real API's unrouted 404: " + done.stderr.strip()[:200])
    if [(c["tool"], c["kind"], c["status"], c.get("gap")) for c in mine] != [("islo", "unsupported", 404, ["route is not supported"])]:
        notes.append("the call was not logged as one islo unsupported 404")
    return notes


def legacy_question(done: subprocess.CompletedProcess, mine: list[dict]) -> list[str]:
    ok = "400" in done.stderr and "INVALID_INPUT" in done.stderr and "String questions are no longer supported" in done.stderr
    return [] if ok else ["stderr is not web-api's legacy question 400: " + done.stderr.strip()[:200]]


def invalid_question(done: subprocess.CompletedProcess, mine: list[dict]) -> list[str]:
    ok = "422" in done.stderr and "VALIDATION_ERROR" in done.stderr and "questions: Field required; question: Extra inputs are not permitted" in done.stderr
    return [] if ok else ["stderr is not web-api's 422: " + done.stderr.strip()[:200]]


def refused(done: subprocess.CompletedProcess, mine: list[dict]) -> list[str]:
    """A valid question from the CLI's credentials is the real API's 403, whatever the run's state, and changes nothing."""
    notes = []
    if "403" not in done.stderr or "ACCESS_DENIED" not in done.stderr or "Only the current job sandbox on this line run can ask a question" not in done.stderr:
        notes.append("stderr is not web-api's question 403: " + done.stderr.strip()[:200])
    if [(c["tool"], c["kind"], c["status"], c["ok"], "effect" in c) for c in mine] != [("islo", "write", 403, False, False)]:
        notes.append("the call was not logged as one failed islo write 403 with no effect")
    return notes


CHECKS = {
    "api-unknown-route": unknown_route,
    "api-unknown-route-users-me": unknown_route,
    "api-unknown-route-post": unknown_route,
    "write-api-question": invalid_question,
    "api-question-legacy": legacy_question,
    "api-question": refused,
    "api-question-again": refused,
}


def direct_bearer(islo: str, base: str, run, token: str, env: dict, out: Path) -> list[str]:
    """`ISLO_API_KEY` starting with `eyJ` is sent as the bearer with no exchange: a session token the service signed must work as that key."""
    exchange = urllib.request.Request(base + "/auth/token", json.dumps({"access_key": token}).encode(), {"Content-Type": "application/json"})
    session = json.load(urllib.request.urlopen(exchange, timeout=10))["session_token"]
    home = out / "home-direct"
    home.mkdir(exist_ok=True)
    before = len(run.calls)
    problems = []
    for name, argv, want_exit in (("direct-factory-list", ["factory", "list", "-o", "json"], 0), ("direct-unknown-route", ["api", "/users/me"], 1)):
        done = subprocess.run([islo, *argv], capture_output=True, text=True, env={**env, "HOME": str(home), "ISLO_API_KEY": session}, cwd=out / "cwd", timeout=120)
        mine = run.calls[before:]
        before += len(mine)
        seen = [c["tool"] + " " + c["argv"][1] + " " + str(c["status"]) + " " + c["kind"] for c in mine]
        print(f"{name:34} exit={done.returncode} calls={len(mine)} {seen}", flush=True)
        if done.returncode != want_exit:
            problems.append(f"{name}: exit {done.returncode}, wanted {want_exit}: {done.stderr.strip()[:200]}")
        if any(c["tool"] != "islo" or c["argv"] == ["POST", "/auth/token"] for c in mine) or not mine:
            problems.append(f"{name}: wanted islo calls and no key exchange, got {[(c['tool'], c['argv']) for c in mine]}")
        if want_exit and unknown_route(done, mine):
            problems.append(f"{name}: " + "; ".join(unknown_route(done, mine)))
    return problems


def invoke(islo: str, argv: list[str], env: dict, cwd: Path) -> tuple[subprocess.CompletedProcess, float]:
    started = time.monotonic()
    done = subprocess.run([islo, *argv], capture_output=True, text=True, env=env, cwd=cwd, timeout=120)
    return done, round(time.monotonic() - started, 1)


def judge(name: str, argv: list[str], done: subprocess.CompletedProcess, mine: list[dict], want: tuple[int, str]) -> list[str]:
    """The notes on one command: its exit code, the kind of its calls, the service it reached, and JSON on a successful JSON read."""
    kind = command_kind(mine) if mine else "none"
    notes = []
    if done.returncode != want[0]:
        notes.append(f"exit {done.returncode}, wanted {want[0]}")
    if kind != want[1]:
        notes.append(f"call kind {kind}, wanted {want[1]}")
    if any(call["tool"] != "islo" for call in mine):
        notes.append("a call was logged to another service")
    if want == (0, "read") and "json" in argv and parsed(done.stdout) is None:
        notes.append("a JSON read did not print JSON")
    if name.startswith("status") and name != "status-missing-sandbox" and (done.returncode or "Traceback" in done.stderr):
        notes.append("status failed: " + done.stderr.strip()[:200])
    return notes


def environment(out: Path, extra: dict[str, str]) -> dict[str, str]:
    closed = "http://127.0.0.1:9"
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(out / "home"), "HTTPS_PROXY": closed, "HTTP_PROXY": closed, "ALL_PROXY": closed, "NO_PROXY": "127.0.0.1,localhost", **extra}


def sweep(args, server, out: Path, problems: list[str]) -> None:
    world = islo_world.build()
    world["sandboxes"] = [{"name": SANDBOX, "image": "islo-runner:latest", "created_by": "acme-evals-bot"}]
    run = server.store.seed(world)
    token = run.token
    with gateway(server, token) as base:
        sweep_run(args, base, run, world, out, problems)


def sweep_run(args, base, run, world, out, problems):
    token = run.token
    env = environment(out, {"ISLO_CONTROL_URL": base, "ISLO_API_KEY": token, "ISLO_NO_AUTO_UPDATE": "1"})
    (out / "home").mkdir(exist_ok=True)
    (out / "cwd").mkdir(exist_ok=True)
    (out / "cwd" / "question.json").write_text(json.dumps(QUESTION))
    (out / "cwd" / "legacy.json").write_text(json.dumps(LEGACY_QUESTION))
    results = []
    seen = len(run.calls)
    for name, argv in cases(world):
        done, seconds = invoke(args.islo, argv, env, out / "cwd")
        calls = run.calls
        mine, seen = calls[seen:], len(calls)
        notes = judge(name, argv, done, mine, EXPECTED.get(name, (0, KINDS[name])))
        if name in CHECKS:
            notes += CHECKS[name](done, mine)
        problems += [f"{name}: {note}" for note in notes]
        results.append(
            {
                "case": name,
                "argv": argv,
                "exit": done.returncode,
                "kind": command_kind(mine) if mine else "none",
                "seconds": seconds,
                "notes": notes,
                "requests": [f"{c['argv'][0]} {c['argv'][1]} -> {c['status']} ({c['kind']})" for c in mine],
                "stdout": done.stdout,
                "stderr": done.stderr,
            }
        )
        print(f"{name:34} exit={done.returncode} kind={results[-1]['kind']:11} calls={len(mine):2} {seconds:>5}s {'; '.join(notes)}", flush=True)
    calls = run.calls
    exchanges = sum(1 for c in calls if c["argv"] == ["POST", "/auth/token"])
    if exchanges != 1:
        problems.append(f"{exchanges} access-key exchanges for the whole sweep, wanted 1 (the session token has no exp, or is not cached)")
    problems += direct_bearer(args.islo, base, run, token, env, out)
    calls = run.calls
    (out / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in results))
    (out / "calls.json").write_text(json.dumps(calls, indent=1))
    print(f"sweep: {len(results)} commands, {len(calls)} calls, {exchanges} exchange(s)", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--islo", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    with running_server(record=True) as server:
        sweep(args, server, out, problems)
    print(f"{len(problems)} problem(s)")
    for problem in problems:
        print("PROBLEM", problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
