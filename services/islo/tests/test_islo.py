"""The Islo service: the control-plane routes the real `islo` CLI calls, answered from a Delegator fixture world."""

import base64
import copy
import json
import re
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from islo import auth, router
from islo.fixtures import PIPELINE, RUNNING_JOB_RUN, WIDGETS, build, run_id
from islo.router import ROUTES

DOCS = Path(__file__).resolve().parents[1] / "docs" / "islo.md"
STATUS_ROUTES = {"/integrations", "/tenants/subscription", "/tenants/regions", "/sandboxes", "/sandboxes/{name}", "/sandboxes/{name}/shares"}


def seed(http, services):
    request = Request(http + "/_doubleagent/seed", json.dumps(services["islo"]).encode(), {"X-Doubleagent-Control-Token": "control", "Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def send(http, token, method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    auth_header = {"Authorization": "Bearer " + token} if token is not None else {}
    selected = auth.run_token(token or "")
    if method == "POST" and path.rstrip("/") == "/auth/token" and isinstance(body, dict):
        selected = body.get("access_key", "")
    request = Request(http + path, data, {"X-Doubleagent-Run-Token": selected, **auth_header, "Content-Type": "application/json", **(headers or {})}, method=method)
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.load(response), response.headers
    except HTTPError as exc:
        return exc.code, json.load(exc), exc.headers


@pytest.fixture(scope="module")
def world():
    return build()


def seeded_islo(store, http, world, **keys):
    seeded = seed(http, {"islo": {**copy.deepcopy(world), **keys}})
    token, run = seeded["run_token"], store.get(seeded["run_id"])

    def call(method, path, body=None, headers=None):
        status, data, _ = send(http, token, method, path, body, headers)
        return status, data

    call.token, call.run, call.state, call.http, call.world = token, run, run.services["islo"], http, world
    call.full = lambda method, path, body=None, headers=None, token=token: send(http, token, method, path, body, headers)
    call.calls = lambda: [c for c in run.calls if c["tool"] == "islo"]
    return call


@pytest.fixture
def islo(store, http, world):
    return seeded_islo(store, http, world)


@pytest.fixture
def manager(store, http, world):
    """The same world, where the caller of `questions` is allowed to ask: the real API only allows a job's sandbox."""
    return seeded_islo(store, http, world, questions_actor="manager")


def fresh_run(store, http, world, **keys):
    seeded = seed(http, {"islo": {**copy.deepcopy(world), **keys}})
    return seeded["run_token"], store.get(seeded["run_id"])


def test_every_route_is_documented_and_has_a_summary():
    docs = DOCS.read_text()
    assert all(entry.handler.__doc__ for entry in ROUTES)
    for entry in ROUTES:
        assert f"| {entry.method} | `{entry.template}` |" in docs, entry
    assert len(ROUTES) == len({(entry.method, entry.template) for entry in ROUTES}) == len(re.findall(r"^\| (?:GET|POST) \| `", docs, re.M))


# --- factory plane: reads -------------------------------------------------------------------------------------


def test_factory_reads(islo, world):
    status, factories = islo("GET", "/factories")
    assert status == 200 and isinstance(factories, list) and [f["key"] for f in factories] == ["widgets", "data-pipeline", "marketing-site"]
    assert islo("GET", "/factories/widgets")[1] == islo("GET", f"/factories/{WIDGETS}")[1]
    assert islo("GET", "/factories/nope")[0] == 404
    status, lines = islo("GET", f"/factories/{WIDGETS}/lines")
    assert status == 200 and isinstance(lines, list) and {line["name"] for line in lines} >= {"implement", "review"}
    assert islo("GET", f"/factories/{WIDGETS}/lines/implement")[1]["name"] == "implement"
    assert islo("GET", f"/factories/{WIDGETS}/lines/nope")[0] == 404
    status, page = islo("GET", "/factories/-/lines?limit=200")
    assert status == 200 and set(page) == {"items", "next_cursor"} and page["next_cursor"] is None and len(page["items"]) >= 2
    first = islo("GET", "/factories/-/lines?limit=1")[1]
    assert len(first["items"]) == 1 and first["next_cursor"]
    assert islo("GET", "/factories/-/lines?limit=1&cursor=" + first["next_cursor"])[1]["items"] != first["items"]


def test_lists_are_bare_arrays_without_an_api_version_and_paged_routes_are_pages(islo, world):
    job = world["jobs"][0]["name"]
    for path in ("/factories", f"/factories/{WIDGETS}/lines", f"/factories/{PIPELINE}/jobs", f"/factories/{PIPELINE}/jobs/{job}/runs"):
        status, data = islo("GET", path)
        assert status == 200 and isinstance(data, list) and data, path
    for path in ("/factories/-/lines", "/factories/-/line-runs", f"/factories/{WIDGETS}/line-runs", f"/factories/{WIDGETS}/line-runs/{run_id(world, '0102')}/events"):
        status, data = islo("GET", path)
        assert status == 200 and isinstance(data, dict) and "items" in data and "next_cursor" in data, path


def test_every_reply_names_the_api_version(islo):
    assert islo.full("GET", "/factories")[2]["X-Islo-Api-Version"] == "2026-02-23"


def test_line_run_list_filters_sorts_and_pages(islo, world):
    base = f"/factories/{WIDGETS}/line-runs"
    everything = islo("GET", base + "?limit=100&include=total")[1]
    assert everything["total"] == len(everything["items"]) >= 4
    assert "total" not in islo("GET", base)[1]
    by_line = islo("GET", base + "?line_name=review")[1]["items"]
    assert by_line and all(item["line_name"] == "review" for item in by_line)
    running = islo("GET", base + "?status=running")[1]["items"]
    assert running and all(item["status"] == "running" for item in running)
    both = islo("GET", base + "?status=running&status=failed")[1]["items"]
    assert {item["status"] for item in both} == {"running", "failed"}
    newest = islo("GET", base + "?sort=-created_at&limit=100")[1]["items"]
    oldest = islo("GET", base + "?sort=created_at&limit=100")[1]["items"]
    assert [i["created_at"] for i in newest] == sorted((i["created_at"] for i in newest), reverse=True)
    assert [i["created_at"] for i in oldest] == sorted(i["created_at"] for i in oldest)
    page = islo("GET", base + "?limit=1")[1]
    assert len(page["items"]) == 1 and page["next_cursor"]
    seen, cursor = [], None
    while True:
        data = islo("GET", base + "?limit=2" + (f"&cursor={cursor}" if cursor else ""))[1]
        seen += [item["id"] for item in data["items"]]
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert seen == [item["id"] for item in everything["items"]]
    status, error = islo("GET", base + "?sort=nonsense")
    assert status == 400 and error["code"] == "INVALID_INPUT"


def test_line_run_search_matches_origin_and_repository_but_not_params(islo, world):
    base = f"/factories/{WIDGETS}/line-runs"
    hits = islo("GET", base + "?q=acme/widgets")[1]["items"]
    assert hits
    assert islo("GET", base + "?q=acme/widgets%2342")[1]["items"]
    assert islo("GET", base + "?q=zzz-no-such-text")[1]["items"] == []
    assert islo("GET", base + "?q=ACME/WIDGETS")[1]["items"] == hits


def test_tenant_line_runs_cover_the_active_factories(islo, world):
    data = islo("GET", "/factories/-/line-runs?limit=100")[1]
    active = {f["id"] for f in world["factories"] if f.get("status", "active") == "active"}
    assert {r["id"] for r in data["items"]} == {r["id"] for r in world["line_runs"] if r["factory_id"] in active}


def test_a_line_run_has_its_detail_events_and_scoping(islo, world):
    done = run_id(world, "0102")
    detail = islo("GET", f"/factories/{WIDGETS}/line-runs/{done}")[1]
    assert detail["id"] == done and detail["stages"] and "run_params" in detail
    assert islo("GET", f"/factories/widgets/line-runs/{done}")[1] == detail
    assert islo("GET", f"/factories/{PIPELINE}/line-runs/{done}")[0] == 404
    assert islo("GET", f"/factories/{WIDGETS}/line-runs/00000000-0000-4000-8000-000000000000")[0] == 404
    events = islo("GET", f"/factories/{WIDGETS}/line-runs/{done}/events")[1]
    assert events["items"] and [e["sequence"] for e in events["items"]] == sorted(e["sequence"] for e in events["items"])
    first = events["items"][0]
    assert all(e["sequence"] > first["sequence"] for e in islo("GET", f"/factories/{WIDGETS}/line-runs/{done}/events?after_sequence={first['sequence']}")[1]["items"])
    kind = first["event_type"]
    only = islo("GET", f"/factories/{WIDGETS}/line-runs/{done}/events?event_types={kind}")[1]["items"]
    assert only and {e["event_type"] for e in only} == {kind}
    one = islo("GET", f"/factories/{WIDGETS}/line-runs/{done}/events?limit=1")[1]
    if len(events["items"]) > 1:
        assert one["next_cursor"] and islo("GET", f"/factories/{WIDGETS}/line-runs/{done}/events?limit=1&cursor={one['next_cursor']}")[1]["items"][0]["sequence"] > one["items"][0]["sequence"]


def test_job_reads(islo, world):
    job = world["jobs"][0]["name"]
    assert [j["name"] for j in islo("GET", f"/factories/{PIPELINE}/jobs")[1]] == [j["name"] for j in world["jobs"] if j["factory_id"] == PIPELINE]
    assert islo("GET", f"/factories/{PIPELINE}/jobs/{job}")[1]["name"] == job
    assert islo("GET", f"/factories/{PIPELINE}/jobs/nope")[0] == 404
    runs = islo("GET", f"/factories/{PIPELINE}/jobs/{job}/runs")[1]
    assert [r["created_at"] for r in runs] == sorted((r["created_at"] for r in runs), reverse=True)
    detail = islo("GET", f"/factories/{PIPELINE}/jobs/{job}/runs/{runs[0]['id']}")[1]
    assert detail["id"] == runs[0]["id"] and "step_timeline" in detail
    assert islo("GET", f"/factories/{WIDGETS}/jobs/{job}/runs/{runs[0]['id']}")[0] == 404
    assert islo("GET", f"/factories/{PIPELINE}/jobs/{job}/runs/00000000-0000-4000-8000-000000000000")[0] == 404


def test_job_runs_by_id_and_step_command_events(islo, world):
    failed = next(r for r in world["job_runs"] if r["status"] == "failed")
    assert islo("GET", f"/job-runs/{failed['id']}")[1]["id"] == failed["id"]
    assert islo("GET", f"/factories/{PIPELINE}/job-runs/{failed['id']}")[1]["id"] == failed["id"]
    assert islo("GET", f"/factories/data-pipeline/job-runs/{failed['id']}")[0] == 200
    assert islo("GET", f"/factories/{WIDGETS}/job-runs/{failed['id']}")[0] == 404
    assert islo("GET", "/job-runs/00000000-0000-4000-8000-000000000000")[0] == 404
    command = next(iter(world["command_events"]))
    assert islo("GET", f"/compute-events/{command}")[1]["command_id"] == command
    assert islo("GET", "/compute-events/c0000000-0000-4000-8000-0000000000ff")[0] == 404


# --- factory plane: writes ------------------------------------------------------------------------------------


def test_starting_a_line_run_adds_it_to_the_world_and_logs_a_write(islo, world):
    body = {"params": {"task": "Add a dark mode toggle"}, "trigger_payload": {"origin": "https://chat.example/archives/D1/p1"}}
    status, started = islo("POST", f"/factories/{WIDGETS}/lines/implement/runs", body)
    assert status == 202 and started["status"] == "pending" and started["run_params"] == {"task": "Add a dark mode toggle"}
    uuid.UUID(started["id"])
    assert islo("GET", f"/factories/{WIDGETS}/line-runs/{started['id']}")[1]["id"] == started["id"]
    assert started["id"] in [r["id"] for r in islo("GET", f"/factories/{WIDGETS}/line-runs?limit=100")[1]["items"]]
    assert started["id"] in [r["id"] for r in islo("GET", f"/factories/{WIDGETS}/line-runs?q=chat.example")[1]["items"]]
    record = islo.calls()[0]
    assert (record["kind"], record["write"], record["route"], record["effect"]) == ("write", True, "/factories/{factory}/lines/{line}/runs", {"line_run": started["id"]})
    assert record["request"]["body"] == body
    assert not any(c["write"] for c in islo.calls()[1:])


def test_a_line_start_names_the_run_from_the_manifest_or_the_request(islo):
    named = islo("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"name": "spike run", "params": {"task": "x"}})[1]
    assert named["name"] == "spike run"
    rendered = islo("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "Fix the footer"}})[1]
    assert rendered["name"] and rendered["name"] != "spike run"


def test_a_start_missing_a_required_parameter_is_a_422_and_creates_nothing(islo):
    before = islo("GET", f"/factories/{WIDGETS}/line-runs?limit=100")[1]["items"]
    status, error = islo("POST", f"/factories/{WIDGETS}/lines/review/runs", {})
    assert status == 422 and error["code"] == "VALIDATION_ERROR" and error["hint"].startswith("missing required run param: ")
    assert islo("GET", f"/factories/{WIDGETS}/line-runs?limit=100")[1]["items"] == before
    record = islo.calls()[1]
    assert (record["kind"], record["ok"], record["status"], "effect" in record) == ("write", False, 422, False)
    assert islo("POST", f"/factories/{WIDGETS}/lines/nope/runs", {})[0] == 404
    assert islo("POST", "/factories/nope/lines/implement/runs", {})[0] == 404


def test_ask_validates_then_records_an_event_and_refuses_a_closed_run(islo, world):
    running, closed = run_id(world, "0101"), run_id(world, "0601")
    base = f"/factories/{WIDGETS}/line-runs"
    status, error = islo("POST", f"{base}/{running}/ask", {})
    assert status == 422 and error["code"] == "VALIDATION_ERROR" and "message" in error["hint"]
    assert islo("POST", f"{base}/{closed}/ask", {"message": "hi"})[0] == 409
    assert islo("POST", f"{base}/00000000-0000-4000-8000-000000000000/ask", {"message": "hi"})[0] == 404
    before = islo("GET", f"{base}/{running}/events")[1]["items"]
    status, data = islo("POST", f"{base}/{running}/ask", {"message": "please look again"})
    assert status == 202 and data["id"] == running
    after = islo("GET", f"{base}/{running}/events")[1]["items"]
    assert len(after) == len(before) + 1 and "please look again" in json.dumps(after)


def test_stop_steer_and_retry_follow_the_runs_state(islo, world):
    running, failed, done = run_id(world, "0101"), run_id(world, "0901"), run_id(world, "0102")
    base = f"/factories/{WIDGETS}/line-runs"
    status, error = islo("POST", f"{base}/{done}/retry", {})
    assert status == 409 and error["code"] == "INVALID_REQUEST" and error["hint"]
    assert islo("POST", f"{base}/{running}/steer", {"stage_name": "review"})[0] == 409
    status, error = islo("POST", f"{base}/{running}/steer", {})
    assert status == 422 and "stage_name" in error["hint"]
    retried = islo("POST", f"{base}/{failed}/retry", {})
    assert retried[0] == 202 and retried[1]["status"] == "running"
    stopped = islo("POST", f"{base}/{running}/stop", {"reason": "check"})
    assert stopped[0] == 202 and stopped[1]["status"] == "stopped"
    assert islo("GET", f"{base}/{running}")[1]["status"] == stopped[1]["status"]
    assert islo("POST", f"{base}/{running}/steer", {"stage_name": "review"})[0] == 202


def stopped_run(islo, world):
    run = run_id(world, "0101")
    assert islo("POST", f"/factories/{WIDGETS}/line-runs/{run}/stop", {"reason": "x"})[0] == 202
    return run


@pytest.mark.parametrize("which", ["0101", "0102"])
def test_retrying_a_run_with_no_failed_stage_is_a_conflict(islo, world, which):
    run = run_id(world, which)
    if which == "0101":
        run = stopped_run(islo, world)
    status, error = islo("POST", f"/factories/{WIDGETS}/line-runs/{run}/retry", {})
    assert (status, error["code"], error["message"]) == (409, "INVALID_REQUEST", "Line run has no failed stage to retry")


@pytest.mark.parametrize(
    ("verb", "body", "hint"),
    [
        ("stop", {"extra": 1}, "extra: Extra inputs are not permitted"),
        ("stop", {"skip_current_stage": "maybe"}, "skip_current_stage: Input should be a valid boolean, unable to interpret input"),
        ("stop", {"reason": 3}, "reason: Input should be a valid string"),
        ("retry", {"reset_usage": []}, "reset_usage: Input should be a valid boolean"),
        ("retry", {"stage_name": "review"}, "stage_name: Extra inputs are not permitted"),
        ("steer", {}, "stage_name: Field required"),
        ("steer", {"stage_name": "review", "params": "x", "fresh_session": 5}, "params: Input should be a valid dictionary; fresh_session: Input should be a valid boolean, unable to interpret input"),
        ("ask", {}, "message: Field required"),
        ("ask", {"message": ""}, "message: String should have at least 1 character"),
        ("ask", {"message": "m", "surprise": 1}, "surprise: Extra inputs are not permitted"),
    ],
)
def test_a_control_body_is_checked_before_the_run_is_looked_up(islo, verb, body, hint):
    status, error = islo("POST", f"/factories/{WIDGETS}/line-runs/00000000-0000-4000-8000-000000000000/{verb}", body)
    assert (status, error["code"], error["hint"]) == (422, "VALIDATION_ERROR", hint)
    assert islo("POST", f"/factories/{WIDGETS}/line-runs/00000000-0000-4000-8000-000000000000/stop", [])[1]["hint"].startswith("Input should be a valid dictionary")


def test_stopping_a_stopped_run_answers_again_and_adds_no_event(islo, world):
    run = stopped_run(islo, world)
    before, status_before = events_of(islo, run), copy.deepcopy(islo.state.world)
    status, again = islo("POST", f"/factories/{WIDGETS}/line-runs/{run}/stop", {"reason": "twice"})
    assert (status, again["status"]) == (202, "stopped") and events_of(islo, run) == before and islo.state.world == status_before


def test_stopping_a_failed_run_is_still_a_conflict(islo, world):
    status, error = islo("POST", f"/factories/{WIDGETS}/line-runs/{run_id(world, '0901')}/stop", {})
    assert (status, error["code"]) == (409, "INVALID_REQUEST")


def test_skipping_the_current_stage_needs_a_manager_and_changes_nothing(islo, world):
    run = run_id(world, "0101")
    before = copy.deepcopy(islo.state.world)
    status, error = islo("POST", f"/factories/{WIDGETS}/line-runs/{run}/stop", {"skip_current_stage": True})
    assert (status, error["code"], error["hint"]) == (422, "VALIDATION_ERROR", "Only a manager can explicitly skip the current stage")
    assert islo.state.world == before
    assert islo("POST", f"/factories/{WIDGETS}/line-runs/{run_id(world, '0901')}/stop", {"skip_current_stage": True})[0] == 422
    assert islo("POST", f"/factories/{WIDGETS}/line-runs/{'0' * 8}-0000-4000-8000-000000000000/stop", {"skip_current_stage": True})[0] == 404


@pytest.mark.parametrize("which", ["stopped", "failed"])
def test_steering_a_stopped_or_failed_run_restarts_the_stage(islo, world, which):
    run = stopped_run(islo, world) if which == "stopped" else run_id(world, "0901")
    stage = "review" if which == "stopped" else "implement"
    status, steered = islo("POST", f"/factories/{WIDGETS}/line-runs/{run}/steer", {"stage_name": stage, "reason": "again", "fresh_session": True})
    assert (status, steered["status"], steered["error_message"], steered["retry"], steered["completed_at"]) == (202, "running", None, None, None)
    shown = [s["status"] for s in steered["stages"]]
    after = events_of(islo, run)
    assert [e["event_type"] for e in after[-2:]] == ["steered", "stage_started"] and after[-2]["payload"]["reason"] == "again"
    read = islo("GET", f"/factories/{WIDGETS}/line-runs/{run}")[1]
    assert read["status"] == "running"
    assert [(s["iteration"], s["status"]) for s in read["stages"]][-1] == (2, "running") and [s["status"] for s in read["stages"]][:-1] == shown


def test_steering_a_running_run_is_a_conflict_and_a_closed_one_is_too(islo, world):
    for suffix, hint in (("0101", "Stop the run first, then steer it."), ("0102", None)):
        status, error = islo("POST", f"/factories/{WIDGETS}/line-runs/{run_id(world, suffix)}/steer", {"stage_name": "review"})
        assert (status, error["code"]) == (409, "INVALID_REQUEST") and (hint is None or error["hint"] == hint)
    assert "no control window to steer into" in islo("POST", f"/factories/{WIDGETS}/line-runs/{run_id(world, '0101')}/steer", {"stage_name": "review"})[1]["message"]


def test_steering_to_an_unknown_stage_is_a_422_and_changes_nothing(islo, world):
    run = stopped_run(islo, world)
    before = copy.deepcopy(islo.state.world)
    status, error = islo("POST", f"/factories/{WIDGETS}/line-runs/{run}/steer", {"stage_name": "no-such-stage"})
    assert (status, error["code"], error["hint"]) == (422, "VALIDATION_ERROR", "Line stage 'no-such-stage' not found") and islo.state.world == before


def test_questions_are_refused_to_cli_credentials_after_the_body_and_the_run_are_checked(islo, world):
    path = question_path
    missing = "00000000-0000-4000-8000-000000000000"
    assert islo("POST", path(missing), {})[0] == 422
    assert islo("POST", path(missing), {"questions": ["why?"]})[0] == 400
    assert islo("POST", path(missing), {"questions": [choice()]})[0] == 404
    for suffix in ("0101", "0102", "0901", "0601"):
        before = copy.deepcopy(islo.state.world)
        status, error = islo("POST", path(run_id(world, suffix)), {"questions": [choice()]})
        assert (status, error["code"], error["message"]) == (403, "ACCESS_DENIED", "Only the current job sandbox on this line run can ask a question")
        assert error["hint"] == "Ask from the sandbox of a running job on this line run." and islo.state.world == before


def test_a_start_with_an_unknown_param_is_a_422_and_creates_nothing(islo):
    before = islo("GET", f"/factories/{WIDGETS}/line-runs?limit=100")[1]["items"]
    status, error = islo("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a", "bogus": 1}})
    assert (status, error["code"], error["hint"]) == (422, "VALIDATION_ERROR", "unknown run params: bogus")
    assert islo("GET", f"/factories/{WIDGETS}/line-runs?limit=100")[1]["items"] == before


def choice(name="q1", kind="single_choice", **fields):
    return {"id": name, "kind": kind, "prompt": "Which environment?", "options": [{"id": "staging", "label": "Staging"}, {"id": "prod", "label": "Production"}], **fields}


def question_path(run, factory=WIDGETS):
    return f"/factories/{factory}/line-runs/{run}/questions"


def events_of(islo, run, **query):
    suffix = "".join(f"&{key}={value}" for key, value in query.items())
    return islo("GET", f"/factories/{WIDGETS}/line-runs/{run}/events?limit=100{suffix}")[1]["items"]


def test_asking_a_question_records_the_event_stops_the_run_and_a_later_read_shows_both(manager, world):
    running = run_id(world, "0101")
    before = events_of(manager, running)
    body = {
        "questions": [
            choice(options=[{"id": "staging", "label": "Staging", "selected": True, "recommended": True}, {"id": "prod", "label": "Production"}]),
            choice("q2", "multi_choice", required=False),
        ],
        "stage_name": "review",
        "briefing": "  Two accounts match.  ",
        "attempted": ["Searched billing"],
        "findings": ["Staging is unpaid"],
    }
    status, item = manager("POST", question_path(running), body)
    assert status == 201
    uuid.UUID(item["id"])
    assert list(item) == ["workflow_run_id", "answer_message", "briefing", "kind", "id", "at", "questions", "stage_name", "answered", "dismissed", "answer", "answers", "raw_text"]
    assert (item["kind"], item["stage_name"], item["answered"], item["dismissed"], item["answer"], item["answers"], item["answer_message"], item["raw_text"]) == (
        "question",
        "review",
        False,
        False,
        None,
        {},
        None,
        None,
    )
    assert item["briefing"] == "Two accounts match.\n\n## What was attempted\n\n- Searched billing\n\n## Findings\n\n- Staging is unpaid"
    assert item["questions"][0] == {
        "id": "q1",
        "kind": "single_choice",
        "prompt": "Which environment?",
        "required": True,
        "options": [{"id": "staging", "label": "Staging", "selected": True, "recommended": True}, {"id": "prod", "label": "Production", "selected": False, "recommended": False}],
    }
    assert item["questions"][1]["required"] is False and item["questions"][1]["kind"] == "multi_choice"
    after = events_of(manager, running)
    assert [e["event_type"] for e in after[len(before) :]] == ["question_asked", "stopped"] and after[: len(before)] == before
    asked, stopped = after[len(before) :]
    assert (asked["id"], asked["created_at"]) == (item["id"], item["at"])
    assert asked["sequence"] == len(before) + 1 and stopped["sequence"] == len(before) + 2
    actor = {"kind": "manager", "workflow_run_id": item["workflow_run_id"]}
    assert asked["payload"] == {
        "actor": actor,
        "questions": [
            {
                "id": "q1",
                "kind": "single_choice",
                "prompt": "Which environment?",
                "options": [{"id": "staging", "label": "Staging", "selected": True, "recommended": True}, {"id": "prod", "label": "Production"}],
            },
            {"id": "q2", "kind": "multi_choice", "prompt": "Which environment?", "options": [{"id": "staging", "label": "Staging"}, {"id": "prod", "label": "Production"}], "required": False},
        ],
        "stage_name": "review",
        "briefing": item["briefing"],
    }
    assert stopped["payload"] == {"reason": "Awaiting an answer", "triggered_by": "manual", "manager_name": None, "manager_session_id": None, "actor": actor, "completed_at": stopped["created_at"]}
    assert manager("GET", f"/factories/{WIDGETS}/line-runs/{running}")[1]["status"] == "stopped"
    assert [i["id"] for i in manager("GET", f"/factories/{WIDGETS}/line-runs?status=stopped")[1]["items"]] == [running]
    assert [e["id"] for e in events_of(manager, running, event_types="question_asked")] == [item["id"]]
    record = next(c for c in manager.calls() if c["write"])
    assert (record["kind"], record["write"], record["ok"], record["status"], record["route"]) == ("write", True, True, 201, "/factories/{factory}/line-runs/{run}/questions")
    assert record["effect"] == {"line_run": running, "question": item["id"], "event": "question_asked", "status": "stopped"} and record["request"]["body"] == body


def test_a_question_without_optional_fields_has_the_minimal_event_and_reply(manager, world):
    running = run_id(world, "0101")
    status, item = manager("POST", question_path(running), {"questions": [choice()]})
    assert status == 201 and "briefing" not in item and item["stage_name"] is None
    asked = events_of(manager, running, event_types="question_asked")[0]
    assert set(asked["payload"]) == {"actor", "questions"} and set(asked["payload"]["questions"][0]) == {"id", "kind", "prompt", "options"}
    assert asked["payload"]["questions"][0]["options"][0] == {"id": "staging", "label": "Staging"}


@pytest.mark.parametrize(("status", "stops"), [("running", True), ("pending", True), ("stopped", False), ("succeeded", False), ("failed", False)])
def test_a_question_stops_only_an_active_run_and_is_recorded_on_every_run_but_a_cancelled_one(manager, world, status, stops):
    target = run_id(world, "0101")
    next(r for r in manager.state.world["line_runs"] if r["id"] == target)["status"] = status
    before = events_of(manager, target)
    assert manager("POST", question_path(target), {"questions": [choice()]})[0] == 201
    kinds = [e["event_type"] for e in events_of(manager, target)[len(before) :]]
    assert kinds == (["question_asked", "stopped"] if stops else ["question_asked"])
    assert manager("GET", f"/factories/{WIDGETS}/line-runs/{target}")[1]["status"] == ("stopped" if stops else status)
    assert next(c for c in manager.calls() if c["write"])["effect"].get("status") == ("stopped" if stops else None)


def test_a_question_on_a_cancelled_run_is_the_conflict_web_api_raises(manager, world):
    target = run_id(world, "0101")
    next(r for r in manager.state.world["line_runs"] if r["id"] == target)["status"] = "cancelled"
    world_before = copy.deepcopy(manager.state.world)
    status, error = manager("POST", question_path(target), {"questions": [choice()]})
    assert (status, error["code"], error["message"], "hint" in error) == (409, "INVALID_REQUEST", "Line run is cancelled", False)
    assert manager.state.world == world_before
    record = manager.calls()[0]
    assert (record["kind"], record["write"], record["ok"], "effect" in record) == ("write", True, False, False)


def test_the_same_question_twice_is_recorded_once_but_still_stops_a_resumed_run(manager, world):
    target = run_id(world, "0101")
    path = question_path(target)
    first = manager("POST", path, {"questions": [choice()]})[1]
    again = manager("POST", path, {"questions": [choice()]})
    assert again[0] == 201 and again[1] == first
    assert manager.calls()[-1]["effect"] == {"line_run": target, "question": first["id"]}  # nothing new recorded: no `event`, and the run was already stopped
    assert [e["event_type"] for e in events_of(manager, target)].count("question_asked") == 1
    assert manager("POST", f"/factories/{WIDGETS}/line-runs/{target}/steer", {"stage_name": "review"})[0] == 202
    resumed = manager("POST", path, {"questions": [choice()]})[1]
    assert resumed["id"] == first["id"] and manager("GET", f"/factories/{WIDGETS}/line-runs/{target}")[1]["status"] == "stopped"
    assert [e["event_type"] for e in events_of(manager, target)].count("question_asked") == 1
    assert [e["event_type"] for e in events_of(manager, target)].count("stopped") == 2
    other = manager("POST", path, {"questions": [choice("q9")]})[1]
    assert other["id"] != first["id"] and [e["event_type"] for e in events_of(manager, target)].count("question_asked") == 2


def test_a_question_to_a_missing_run_or_factory_is_a_404_and_the_body_is_checked_first(manager, world):
    done = run_id(world, "0102")
    for path in (question_path("00000000-0000-4000-8000-000000000000"), question_path(done, PIPELINE), question_path(done, "nope")):
        status, error = manager("POST", path, {"questions": [choice()]})
        assert (status, error["code"]) == (404, "RESOURCE_NOT_FOUND"), path
    status, error = manager("POST", question_path("00000000-0000-4000-8000-000000000000"), {})
    assert (status, error["code"], error["hint"]) == (422, "VALIDATION_ERROR", "questions: Field required")
    assert manager("POST", question_path(done, "widgets"), {"questions": [choice()]})[0] == 201  # a factory key works like an id


BAD = [
    ({}, 422, "VALIDATION_ERROR", "questions: Field required"),
    ({"question": "why?"}, 422, "VALIDATION_ERROR", "questions: Field required; question: Extra inputs are not permitted"),
    ({"questions": []}, 422, "VALIDATION_ERROR", "questions: List should have at least 1 item after validation, not 0"),
    ({"questions": [choice(f"q{i}") for i in range(11)]}, 422, "VALIDATION_ERROR", "questions: List should have at most 10 items after validation, not 11"),
    ({"questions": "which?"}, 422, "VALIDATION_ERROR", "questions: Input should be a valid list"),
    (
        {"questions": ["which environment?"]},
        400,
        "INVALID_INPUT",
        "questions: String questions are no longer supported. Send question objects with kind single_choice or multi_choice and 1 to 8 explicit options. Other is added automatically.",
    ),
    ({"questions": [7]}, 422, "VALIDATION_ERROR", "questions.0: Input should be a valid dictionary or object to extract fields from"),
    (
        {"questions": [{"id": "q1", "kind": "text", "prompt": "Why?"}]},
        422,
        "VALIDATION_ERROR",
        "questions.0.kind: Input should be 'single_choice' or 'multi_choice'; questions.0.options: Field required",
    ),
    (
        {"questions": [{"id": "", "kind": "single_choice", "prompt": 3, "options": "no", "required": "maybe"}]},
        422,
        "VALIDATION_ERROR",
        "questions.0.id: String should have at least 1 character; questions.0.prompt: Input should be a valid string; questions.0.options: Input should be a valid list; questions.0.required: Input should be a valid boolean, unable to interpret input",
    ),
    ({"questions": [choice(options=[])]}, 422, "VALIDATION_ERROR", "questions.0.options: List should have at least 1 item after validation, not 0"),
    ({"questions": [choice(options=[{"id": str(i), "label": "x"} for i in range(9)])]}, 422, "VALIDATION_ERROR", "questions.0.options: List should have at most 8 items after validation, not 9"),
    (
        {"questions": [choice(options=[{"id": "a"}, {"id": "b", "label": 1, "selected": []}, "x"])]},
        422,
        "VALIDATION_ERROR",
        "questions.0.options.0.label: Field required; questions.0.options.1.label: Input should be a valid string; questions.0.options.1.selected: Input should be a valid boolean; questions.0.options.2: Input should be a valid dictionary or object to extract fields from",
    ),
    ({"questions": [choice(options=[{"id": "a", "label": "A"}, {"id": "a", "label": "B"}])]}, 422, "VALIDATION_ERROR", "questions.0: Value error, Option ids must be unique"),
    (
        {"questions": [choice(options=[{"id": "a", "label": "A", "selected": True}, {"id": "b", "label": "B", "selected": True}])]},
        422,
        "VALIDATION_ERROR",
        "questions.0: Value error, Single-choice questions allow at most one selected option",
    ),
    ({"questions": [choice(), choice()]}, 422, "VALIDATION_ERROR", "Value error, Question ids must be unique"),
    (
        {"questions": [choice()], "stage_name": 3, "briefing": "   ", "attempted": "x", "findings": [1]},
        422,
        "VALIDATION_ERROR",
        "stage_name: Input should be a valid string; briefing: String should have at least 1 character; attempted: Input should be a valid list; findings.0: Input should be a valid string",
    ),
    ({"questions": [choice()], "briefing": "b" * 4001}, 422, "VALIDATION_ERROR", "briefing: String should have at most 4000 characters"),
    (
        {"questions": ["x"], "stage_name": 3},
        400,
        "INVALID_INPUT",
        "questions: String questions are no longer supported. Send question objects with kind single_choice or multi_choice and 1 to 8 explicit options. Other is added automatically.; stage_name: Input should be a valid string",
    ),
]


@pytest.mark.parametrize(("body", "status", "code", "hint"), BAD)
def test_an_invalid_question_body_is_web_apis_error_and_changes_nothing(islo, world, body, status, code, hint):
    target = run_id(world, "0101")
    before = copy.deepcopy(islo.state.world)
    got, error = islo("POST", question_path(target), body)
    assert (got, error["code"], error["hint"]) == (status, code, hint)
    assert error["message"] == ("Invalid request parameters" if status == 422 else "Invalid input")
    assert islo.state.world == before
    record = islo.calls()[0]
    assert (record["kind"], record["write"], record["ok"], record["status"], "effect" in record) == ("write", True, False, status, False)


def test_the_lenient_values_pydantic_accepts_are_accepted(manager, world):
    body = {
        "questions": [choice(required="no", options=[{"id": "a", "label": "A", "selected": "yes", "recommended": 1}, {"id": "b", "label": "B", "selected": 0.0}])],
        "stage_name": None,
        "briefing": None,
        "attempted": [],
        "findings": [],
    }
    status, item = manager("POST", question_path(run_id(world, "0101")), body)
    assert status == 201 and "briefing" not in item
    assert item["questions"][0]["required"] is False and [(o["selected"], o["recommended"]) for o in item["questions"][0]["options"]] == [(True, True), (False, False)]


def test_a_question_that_fails_after_it_changed_the_world_is_rolled_back(manager, world, monkeypatch):
    from islo import questions

    def refuse(event, asked):
        raise router.IsloError("INVALID_REQUEST", "nope")

    monkeypatch.setattr(questions, "item", refuse)
    before = copy.deepcopy(manager.state.world)
    target = run_id(world, "0101")
    assert manager("POST", question_path(target), {"questions": [choice()]})[0] == 409
    assert manager.state.world == before and manager("GET", f"/factories/{WIDGETS}/line-runs/{target}")[1]["status"] == "running"
    record = manager.calls()[0]
    assert (record["kind"], record["write"], record["ok"], "effect" in record) == ("write", True, False, False)


def test_a_question_takes_a_position_so_ids_and_times_are_a_pure_function_of_the_calls(store, http, world):
    answers = []
    for _ in range(2):
        token, run = fresh_run(store, http, world, questions_actor="manager")
        target = run_id(world, "0101")
        asked = send(http, token, "POST", question_path(target), {"questions": [choice()]})[1]
        later = send(http, token, "POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a"}})[1]
        answers.append((asked, later["created_at"], send(http, token, "GET", f"/factories/{WIDGETS}/line-runs/{target}/events?limit=100")[1]))
    assert answers[0] == answers[1]
    assert answers[0][0]["at"] < answers[0][1]


def test_job_run_starts_running_and_settles_after_one_fetch(islo, world):
    job = world["jobs"][0]["name"]
    status, started = islo("POST", f"/factories/{PIPELINE}/jobs/{job}/runs", {"params": {"x": "1"}})
    assert status == 202 and started["status"] == "running"
    path = f"/factories/{PIPELINE}/jobs/{job}/runs/{started['id']}"
    assert islo("GET", path)[1]["status"] == "running"
    assert islo("GET", path)[1]["status"] == "succeeded"
    assert islo("GET", path)[1]["status"] == "succeeded"
    assert islo("GET", f"/factories/{PIPELINE}/jobs/{job}/runs")[1][0]["status"] == "succeeded"
    assert islo("GET", f"/job-runs/{started['id']}")[1]["status"] == "succeeded"


def test_a_job_run_started_by_a_write_is_running_in_the_list_until_it_is_fetched(islo, world):
    job = world["jobs"][0]["name"]
    started = islo("POST", f"/factories/{PIPELINE}/jobs/{job}/runs", {})[1]
    listed = islo("GET", f"/factories/{PIPELINE}/jobs/{job}/runs")[1]
    assert next(r for r in listed if r["id"] == started["id"])["status"] == "running"


def test_a_running_job_run_the_world_supplies_stays_running_and_can_be_stopped(islo, world):
    job = world["jobs"][0]["name"]
    path = f"/factories/{PIPELINE}/jobs/{job}/runs/{RUNNING_JOB_RUN}"
    assert [islo("GET", path)[1]["status"] for _ in range(3)] == ["running"] * 3
    stopped = islo("POST", path + "/stop", {})
    assert stopped[0] == 202 and stopped[1]["status"] == "cancelled"
    assert islo("GET", path)[1]["status"] == "cancelled"
    status, error = islo("POST", path + "/stop", {})
    assert status == 409 and error["code"] == "INVALID_REQUEST"


def test_a_finished_job_run_cannot_be_stopped(islo, world):
    job = world["jobs"][0]["name"]
    failed = next(r["id"] for r in world["job_runs"] if r["status"] == "failed")
    assert islo("POST", f"/factories/{PIPELINE}/jobs/{job}/runs/{failed}/stop", {})[0] == 409
    assert islo("POST", f"/factories/{PIPELINE}/jobs/nope/runs", {})[0] == 404


# --- determinism ----------------------------------------------------------------------------------------------


def test_the_same_world_and_calls_give_the_same_ids_and_times(store, http, world):
    answers = []
    for _ in range(2):
        token, run = fresh_run(store, http, world)
        job = world["jobs"][0]["name"]
        steps = [
            ("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a"}}),
            ("POST", f"/factories/{PIPELINE}/jobs/{job}/runs", {}),
            ("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a"}}),
            ("GET", f"/factories/{WIDGETS}/line-runs?limit=100", None),
            ("GET", f"/factories/{PIPELINE}/jobs/{job}/runs", None),
        ]
        answers.append([send(http, token, *step)[:2] for step in steps])
    assert answers[0] == answers[1]
    first, second = answers[0][0][1], answers[0][2][1]
    assert first["id"] != second["id"] and first["created_at"] != second["created_at"]


def test_a_failed_write_takes_a_position_so_later_ids_and_times_move_on(store, http, world):
    body = {"params": {"task": "a"}}
    path = f"/factories/{WIDGETS}/lines/implement/runs"
    token, _ = fresh_run(store, http, world)
    plain = send(http, token, "POST", path, body)[1]
    token, _ = fresh_run(store, http, world)
    assert send(http, token, "POST", f"/factories/{WIDGETS}/lines/review/runs", {})[0] == 422
    later = send(http, token, "POST", path, body)[1]
    assert later["id"] != plain["id"] and later["created_at"] > plain["created_at"]


def test_the_session_clock_is_the_worlds_now(islo, world):
    created = islo("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a"}})[1]["created_at"]
    assert created.startswith("2026-11-20T09:00:00") and created.endswith("+00:00")


# --- authentication -------------------------------------------------------------------------------------------


def claims(token):
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def test_the_access_key_exchange_returns_a_session_jwt_the_cli_can_cache(islo):
    status, data, headers = send(islo.http, "", "POST", "/auth/token", {"access_key": islo.token})
    assert status == 200 and set(data) == {"session_token"}
    header, payload, signature = data["session_token"].split(".")
    assert json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))["alg"] == "HS256" and signature
    claim = claims(data["session_token"])
    assert claim["tenant_name"] == "acme-evals" and claim["exp"] > claim["iat"] + 365 * 86400
    assert len(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))) % 3 == 0 and "=" not in payload
    record = islo.calls()[0]
    assert (record["kind"], record["write"], record["status"]) == ("read", False, 200)


def test_the_session_token_and_the_run_token_both_work_as_the_bearer(islo):
    session = send(islo.http, "", "POST", "/auth/token", {"access_key": islo.token})[1]["session_token"]
    assert islo.full("GET", "/factories", token=session)[0] == 200
    assert islo.full("GET", "/factories", token=islo.token)[0] == 200


def test_the_exchange_is_deterministic_for_a_run(islo):
    one = send(islo.http, "", "POST", "/auth/token", {"access_key": islo.token})[1]
    two = send(islo.http, "", "POST", "/auth/token", {"access_key": islo.token})[1]
    assert one == two


def test_a_bearer_that_is_a_jwt_without_the_run_claim_is_refused(islo):
    forged = ".".join(base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=") for part in ({"alg": "HS256"}, {"sub": "x"})) + ".sig"
    assert islo.full("GET", "/factories", token=forged)[0] == 401
    assert auth.run_token("not a jwt") == "not a jwt" and auth.run_token("a.b.c") == "a.b.c"


def test_a_reset_run_refuses_its_tokens(store, http, world):
    token, run = fresh_run(store, http, world)
    session = send(http, "", "POST", "/auth/token", {"access_key": token})[1]["session_token"]
    store.reset(run.run_id)
    assert send(http, token, "GET", "/factories")[0] == 401
    assert send(http, session, "GET", "/factories")[0] == 401
    assert send(http, "", "POST", "/auth/token", {"access_key": token})[0] == 401


def exchange(http, token):
    return send(http, "", "POST", "/auth/token", {"access_key": token})[1]["session_token"]


def reshape(session, **changes):
    """The session token with some payload claims changed and the signature kept."""
    header, payload, signature = session.split(".")
    decoded = {**claims(session), **changes}
    return ".".join((header, base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode().rstrip("="), signature))


def test_a_session_token_is_signed_with_the_run_token_and_only_that_verifies_it(islo, store, http, world):
    session = exchange(http, islo.token)
    assert auth.session_run_token(session) == islo.token and auth.run_token(session) == islo.token
    other_token, _ = fresh_run(store, http, world)
    other = exchange(http, other_token)
    assert auth.session_run_token(other) == other_token != islo.token
    forged = [
        reshape(session, tenant_name="elsewhere"),
        reshape(session, run=other_token),
        reshape(session, svc="github"),
        reshape(session, iss="islo"),
        reshape(session, run=7),
        ".".join([session.split(".")[0], session.split(".")[1], "x" * 43]),
        session.rsplit(".", 1)[0] + ".",
        "a.b.c",
        "x",
        "",
        "é.é.é",
    ]
    for bogus in forged:
        assert auth.session_run_token(bogus) is None, bogus
        assert auth.run_token(bogus) == bogus


def test_a_session_token_is_the_islo_key_too(islo, http):
    """`ISLO_API_KEY` starting with `eyJ` is sent as the bearer as is, with no exchange: a session token the service signed works as that key."""
    session = exchange(http, islo.token)
    assert send(http, session, "GET", "/factories")[0] == 200
    status, data, _ = send(http, session, "GET", "/users/me")
    assert (status, data) == (404, {"detail": "Not Found"})  # the real tenant's body for an unrouted path
    assert [(c["tool"], c["kind"], c["status"]) for c in islo.run.calls[-2:]] == [("islo", "read", 200), ("islo", "unsupported", 404)]


def test_a_session_token_of_a_reset_run_is_islos_401_on_any_path(store, http, world):
    token, run = fresh_run(store, http, world)
    session = exchange(http, token)
    store.reset(run.run_id)
    status, data, _ = send(http, session, "GET", "/users/me")
    assert (status, data) == (401, {"message": "run credential required"})


# --- errors and the request id --------------------------------------------------------------------------------


def test_every_error_echoes_the_clients_request_id_in_the_body_and_the_header(islo):
    cases = [
        ("GET", "/factories/nope", None, 404, "RESOURCE_NOT_FOUND"),
        ("GET", f"/factories/{WIDGETS}/line-runs?sort=zzz", None, 400, "INVALID_INPUT"),
        ("POST", f"/factories/{WIDGETS}/lines/review/runs", {}, 422, "VALIDATION_ERROR"),
        ("POST", f"/factories/{PIPELINE}/jobs/{islo.world['jobs'][0]['name']}/runs/{next(r['id'] for r in islo.world['job_runs'] if r['status'] == 'failed')}/stop", {}, 409, "INVALID_REQUEST"),
    ]
    for method, path, body, status, code in cases:
        rid = str(uuid.uuid4())
        got, data, headers = islo.full(method, path, body, {"X-Request-Id": rid})
        assert (got, data["code"], data["request_id"], headers["X-Request-ID"]) == (status, code, rid, rid), path
    got, data, headers = islo.full("GET", "/factories", token="wrong", headers={"X-Request-Id": "abc-123", "X-Doubleagent-Run-Token": islo.token})
    assert (got, data["request_id"], headers["X-Request-ID"]) == (401, "abc-123", "abc-123")
    got, data, headers = send(islo.http, "", "POST", "/auth/token", {"access_key": "nope"}, {"X-Request-Id": "abc-124", "X-Doubleagent-Run-Token": islo.token})
    assert (got, data["request_id"]) == (401, "abc-124")


def test_an_error_without_a_request_id_gets_the_same_derived_one_every_time(islo):
    one = islo("GET", "/factories/nope")[1]["request_id"]
    assert uuid.UUID(one) and islo("GET", "/factories/nope")[1]["request_id"] == one
    assert islo("GET", "/factories/other")[1]["request_id"] != one
    _, data, headers = islo.full("GET", "/factories/nope")
    assert headers["X-Request-ID"] == data["request_id"] == one


def test_a_success_carries_a_request_id_header_even_when_none_was_sent(islo):
    assert uuid.UUID(islo.full("GET", "/factories")[2]["X-Request-ID"])


def test_the_request_id_is_in_the_call_log(islo):
    islo.full("GET", "/factories", headers={"X-Request-Id": "log-me-1"})
    islo.full("GET", "/factories/nope", headers={"x-request-id": "log-me-2"})
    islo.full("GET", "/factories")
    ids = [c.get("request_id") for c in islo.calls()]
    assert ids == ["log-me-1", "log-me-2", None]


def test_the_unauthenticated_call_is_not_logged(islo):
    islo.full("GET", "/factories", token="wrong")
    assert islo.calls() == []


def test_unknown_routes_are_the_fastapi_404_and_logged_unsupported(islo):
    for method, path in (
        ("GET", "/factories/-/nothing-here"),
        ("GET", f"/factories/{WIDGETS}/nothing"),
        ("POST", "/factories"),
        ("DELETE", f"/factories/{WIDGETS}"),
        ("GET", "/job-runs"),
        ("PUT", f"/factories/{WIDGETS}/lines"),
    ):
        status, data = islo(method, path, {} if method in ("POST", "PUT", "PATCH") else None)
        assert (status, data) == (404, {"detail": "Not Found"}), (method, path)
    assert [c["kind"] for c in islo.calls()] == ["unsupported"] * 6
    assert all(c["gap"] == ["route is not supported"] and c["write"] == (c["request"]["method"] != "GET") for c in islo.calls())
    assert all(c["tool"] == "islo" for c in islo.run.calls)


def test_trailing_slashes_and_encoded_names_match(islo):
    assert islo("GET", "/factories/")[0] == 200
    assert islo("GET", f"/factories/{WIDGETS}/lines/implement/")[1]["name"] == "implement"
    assert islo("GET", f"/factories/{WIDGETS}/lines/imp%6Cement")[1]["name"] == "implement"


# --- classification and transactions --------------------------------------------------------------------------


def sweep(world):
    """Every non-status route with the `islo` command that calls it: (argv, method, path, body)."""
    running, done, failed = run_id(world, "0101"), run_id(world, "0102"), run_id(world, "0901")
    job = world["jobs"][0]["name"]
    job_run = next(r["id"] for r in world["job_runs"] if r["status"] == "failed")
    command = next(iter(world["command_events"]))
    W, P = f"/factories/{WIDGETS}", f"/factories/{PIPELINE}"
    f, p = ["--factory", WIDGETS], ["--factory", PIPELINE]
    return [
        (["factory", "list"], "GET", "/factories", None),
        ([*f, "factory", "current"], "GET", W, None),
        (["factory", "get", "widgets"], "GET", "/factories/widgets", None),
        (["factory", "line", "list"], "GET", "/factories/-/lines", None),
        ([*f, "factory", "line", "list"], "GET", f"{W}/lines", None),
        ([*f, "factory", "line", "get", "implement"], "GET", f"{W}/lines/implement", None),
        (["factory", "line-run", "list"], "GET", "/factories/-/line-runs", None),
        ([*f, "factory", "line-run", "list"], "GET", f"{W}/line-runs", None),
        ([*f, "factory", "line-run", "status", running], "GET", f"{W}/line-runs/{running}", None),
        ([*f, "factory", "line-run", "stages", running], "GET", f"{W}/line-runs/{running}", None),
        ([*f, "factory", "line-run", "events", done], "GET", f"{W}/line-runs/{done}/events", None),
        ([*f, "agent", "list"], "GET", f"{W}/agents", None),
        ([*f, "agent", "get", "reviewer"], "GET", f"{W}/agents/reviewer", None),
        ([*p, "job", "list"], "GET", f"{P}/jobs", None),
        ([*p, "job", "get", job], "GET", f"{P}/jobs/{job}", None),
        ([*p, "job", "runs", job], "GET", f"{P}/jobs/{job}/runs", None),
        ([*p, "job", "status", job, job_run], "GET", f"{P}/jobs/{job}/runs/{job_run}", None),
        ([*p, "job", "event", command], "GET", f"/compute-events/{command}", None),
        (["api", f"/job-runs/{job_run}"], "GET", f"/job-runs/{job_run}", None),
        (["api", f"/factories/{PIPELINE}/job-runs/{job_run}"], "GET", f"{P}/job-runs/{job_run}", None),
        ([*f, "factory", "line", "run", "implement", "--param", "task=x"], "POST", f"{W}/lines/implement/runs", {"params": {"task": "x"}}),
        ([*f, "factory", "line-run", "ask", running, "--message", "hi"], "POST", f"{W}/line-runs/{running}/ask", {"message": "hi"}),
        ([*f, "factory", "line-run", "steer", running, "review"], "POST", f"{W}/line-runs/{running}/steer", {"stage_name": "review"}),
        ([*f, "factory", "line-run", "stop", running], "POST", f"{W}/line-runs/{running}/stop", {}),
        ([*f, "factory", "line-run", "retry", failed], "POST", f"{W}/line-runs/{failed}/retry", {}),
        (["api", "-X", "POST", f"{W}/line-runs/{running}/questions", "--input", "question.json"], "POST", f"{W}/line-runs/{running}/questions", {"questions": [choice()]}),
        ([*p, "job", "run", job], "POST", f"{P}/jobs/{job}/runs", {}),
        ([*p, "job", "stop", job, RUNNING_JOB_RUN], "POST", f"{P}/jobs/{job}/runs/{RUNNING_JOB_RUN}/stop", {}),
    ]


def test_the_sweep_walks_the_27_routes_the_delegator_and_the_chat_use(islo):
    assert len([entry for entry in ROUTES if entry.template not in STATUS_ROUTES]) == 27


def test_a_failed_write_is_still_a_logged_write_and_changes_nothing(islo):
    before = copy.deepcopy(islo.state.world)
    for method, path, body in (
        ("POST", f"/factories/{WIDGETS}/lines/review/runs", {}),
        ("POST", f"/factories/{WIDGETS}/line-runs/{run_id(islo.world, '0601')}/ask", {"message": "x"}),
        ("POST", f"/factories/{WIDGETS}/line-runs/{run_id(islo.world, '0101')}/ask", {}),
    ):
        assert islo(method, path, body)[0] >= 400
    assert islo.state.world == before
    assert [(c["kind"], c["ok"]) for c in islo.calls()] == [("write", False)] * 3


def test_a_request_that_mutates_and_then_fails_is_rolled_back(islo):
    @router.route("POST", "/factories/{factory}/_mutates")
    def mutates(state, request, args):
        state.world["factories"].append({"id": "half-done", "key": "half"})
        state.world["line_runs"][0]["status"] = "corrupted"
        raise router.IsloError("INVALID_REQUEST", "nope")

    try:
        before = copy.deepcopy(islo.state.world)
        status, error = islo("POST", f"/factories/{WIDGETS}/_mutates", {})
        assert status == 409 and error["code"] == "INVALID_REQUEST"
        assert islo.state.world == before
        assert [f["key"] for f in islo("GET", "/factories")[1]] == ["widgets", "data-pipeline", "marketing-site"]
    finally:
        router.ROUTES.remove(next(r for r in router.ROUTES if r.handler.__name__ in ("mutates", "crashes")))


def test_a_crash_in_a_handler_rolls_back_and_the_run_continues(islo):
    @router.route("POST", "/factories/{factory}/_crashes")
    def crashes(state, request, args):
        state.world["factories"].clear()
        raise RuntimeError("boom")

    try:
        before = copy.deepcopy(islo.state.world)
        try:
            islo("POST", f"/factories/{WIDGETS}/_crashes", {})
        except Exception:
            pass
        assert islo.state.world == before
        assert islo("GET", "/factories")[0] == 200
    finally:
        router.ROUTES.remove(next(r for r in router.ROUTES if r.handler.__name__ in ("mutates", "crashes")))


def test_a_successful_write_is_kept(islo):
    islo("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a"}})
    assert len(islo.state.world["line_runs"]) == len(islo.world["line_runs"]) + 1


def test_the_seed_world_is_not_changed_by_the_run(islo, world):
    before = copy.deepcopy(world)
    islo("POST", f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a"}})
    assert world == before


# --- seeding --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda w: w.pop("id"), "world needs a nonempty id"),
        (lambda w: w.update(id=""), "world needs a nonempty id"),
        (lambda w: w.update(id=7), "world needs a nonempty id"),
        (lambda w: w.update(factories={}), "factories must be an array of objects"),
        (lambda w: w.update(job_runs=["x"]), "job_runs must be an array of objects"),
        (lambda w: w.update(sandboxes="x"), "sandboxes must be an array of objects"),
        (lambda w: w.update(command_events=[]), "command_events must be an object"),
        (lambda w: w["factories"].append({"id": "f"}), "a factory needs an id and a key"),
    ],
)
def test_a_bad_world_is_a_clear_422_and_seeds_nothing(store, http, world, mutate, message):
    bad = copy.deepcopy(world)
    mutate(bad)
    request = Request(http + "/_doubleagent/seed", json.dumps(bad).encode(), {"X-Doubleagent-Control-Token": "control", "Content-Type": "application/json"})
    with pytest.raises(HTTPError) as caught:
        urlopen(request, timeout=5)
    assert caught.value.code == 422 and message in json.load(caught.value)["message"]
    assert not store.runs


def test_a_sparse_world_is_filled_in_and_serves_empty_lists(store, http):
    token, run = fresh_run(store, http, {"id": "empty"})
    assert send(http, token, "GET", "/factories")[1] == []
    assert send(http, token, "GET", "/factories/-/lines")[1] == {"items": [], "next_cursor": None}
    assert send(http, token, "GET", "/factories/x")[0] == 404
    assert run.services["islo"].world["now"] == "2026-01-01T00:00:00Z"


def snapshot(islo, run):
    return islo("GET", f"/factories/{WIDGETS}/line-runs/{run}")[1], events_of(islo, run)


def test_a_run_that_is_executing_again_refuses_retry_and_steer_and_changes_nothing(islo, world):
    run, base = run_id(world, "0901"), f"/factories/{WIDGETS}/line-runs/{run_id(world, '0901')}"
    assert islo("POST", f"{base}/retry", {})[0] == 202
    before = snapshot(islo, run)
    assert [s["status"] for s in before[0]["stages"]][-2:] == ["failed", "running"]
    for verb, body in (("retry", {}), ("steer", {"stage_name": "implement"})):
        status, error = islo("POST", f"{base}/{verb}", body)
        assert (status, error["code"]) == (409, "INVALID_REQUEST"), verb
        assert snapshot(islo, run) == before, verb
    assert "no failed stage to retry" in islo("POST", f"{base}/retry", {})[1]["message"]


def test_retry_after_a_stop_is_a_conflict_because_the_old_failure_is_behind_a_newer_attempt(islo, world):
    run, base = run_id(world, "0901"), f"/factories/{WIDGETS}/line-runs/{run_id(world, '0901')}"
    assert islo("POST", f"{base}/retry", {})[0] == 202
    assert islo("POST", f"{base}/stop", {"reason": "x"})[1]["status"] == "stopped"
    before = snapshot(islo, run)
    status, error = islo("POST", f"{base}/retry", {})
    assert (status, error["code"], error["message"]) == (409, "INVALID_REQUEST", "Line run has no failed stage to retry")
    assert snapshot(islo, run) == before
    assert islo("POST", f"{base}/steer", {"stage_name": "implement"})[0] == 202


def test_retrying_a_failed_run_starts_the_stage_again_and_the_reply_shows_the_old_rows(islo, world):
    run = run_id(world, "0901")
    before = [(s["stage_name"], s["status"]) for s in islo("GET", f"/factories/{WIDGETS}/line-runs/{run}")[1]["stages"]]
    status, retried = islo("POST", f"/factories/{WIDGETS}/line-runs/{run}/retry", {})
    assert (status, retried["status"], retried["error_message"]) == (202, "running", None) and [(s["stage_name"], s["status"]) for s in retried["stages"]] == before
    assert [e["event_type"] for e in events_of(islo, run)[-2:]] == ["retried", "stage_started"]
    read = islo("GET", f"/factories/{WIDGETS}/line-runs/{run}")[1]["stages"]
    assert len(read) == len(before) + 1 and (read[-1]["iteration"], read[-1]["status"]) == (2, "running")


def test_a_wrong_access_key_or_none_is_the_real_401(islo):
    for body in ({"access_key": "nope"}, {}, {"access_key": ""}):
        status, data, headers = send(islo.http, "", "POST", "/auth/token", body, headers={"X-Doubleagent-Run-Token": islo.token})
        assert status == 401 and data["code"] == "AUTH_REQUIRED" and data["message"] == "Authentication required" and data["request_id"]
        assert "WWW-Authenticate" not in headers
    request = Request(islo.http + "/auth/token", b"not json", {"Content-Type": "application/json", "X-Doubleagent-Run-Token": islo.token}, method="POST")
    with pytest.raises(HTTPError) as caught:
        urlopen(request, timeout=5)
    assert caught.value.code == 401 and json.load(caught.value)["code"] == "AUTH_REQUIRED"


@pytest.mark.parametrize("token", [None, "", "wrong-token", "control"])
def test_an_unauthenticated_call_is_the_web_api_401(islo, token):
    status, data, headers = islo.full("GET", "/factories", token=token, headers={"X-Doubleagent-Run-Token": islo.token})
    assert status == 401 and set(data) == {"code", "message", "request_id"}
    assert (data["code"], data["message"]) == ("AUTH_REQUIRED", "Authentication required")
    assert "WWW-Authenticate" not in headers


def test_basic_auth_with_the_run_token_is_accepted_like_the_other_services(islo):
    encoded = base64.b64encode(b"x:" + islo.token.encode()).decode()
    request = Request(islo.http + "/factories", headers={"Authorization": "Basic " + encoded, "X-Doubleagent-Run-Token": islo.token})
    with urlopen(request, timeout=5) as response:
        assert response.status == 200
