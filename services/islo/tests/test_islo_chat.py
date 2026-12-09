"""The Islo calls a tenant chat makes (ISL-2882): questions on the chat's own run, run discovery and inspection, Agents, ask and start.

The chat is a line run with no line (`line_name: null`), as web-api records a tenant agent chat. Write behavior follows web-api at the ref
`delegator-eval/WEB_API_REF` pins, because writes are never recorded against the real tenant; read shapes and errors were measured read-only.
"""

import copy
import json

import pytest

from islo.fixtures import ENGINEER, LINTER, REVIEWER, WIDGETS, build, run_id
from tests.test_islo import seeded_islo

CHAT = "20000000-0000-4000-8000-00000000c4a7"
CANCELLED_CHAT = "20000000-0000-4000-8000-00000000c4a8"


def chat_run(run_id_: str, status: str) -> dict:
    return {
        "id": run_id_,
        "factory_id": WIDGETS,
        "line_name": None,
        "status": status,
        "name": "Chat with Alice",
        "created_at": "2026-11-20T08:59:00+00:00",
        "run_params": {},
        "stages": [],
        "artifacts": [],
    }


@pytest.fixture(scope="module")
def chat_world():
    world = build()
    world["line_runs"] += [chat_run(CHAT, "running"), chat_run(CANCELLED_CHAT, "cancelled")]
    return world


@pytest.fixture
def chat(store, http, chat_world):
    """The chat world, with the manager as the caller of `questions` (the only caller outside a job sandbox that may ask)."""
    return seeded_islo(store, http, chat_world, questions_actor="manager")


def batch(**fields):
    question = {"id": "target", "kind": "single_choice", "prompt": "Which target?", "options": [{"id": "pr", "label": "A pull request"}, {"id": "branch", "label": "A branch"}]}
    return {"questions": [question], **fields}


def questions(run=CHAT):
    return f"/factories/{WIDGETS}/line-runs/{run}/questions"


def events(call, run=CHAT):
    return call("GET", f"/factories/{WIDGETS}/line-runs/{run}/events")[1]["items"]


# --- S1: a question on the chat's own run --------------------------------------------------------------------------


def test_s1_a_question_on_the_unlined_chat_is_recorded_and_the_chat_keeps_running(chat):
    status, item = chat("POST", questions(), batch(briefing="Choose what to fix."))
    assert status == 201
    assert {"id", "at", "questions", "workflow_run_id"} <= set(item) and item["workflow_run_id"] and item["stage_name"] is None
    timeline = events(chat)
    asked = [e for e in timeline if e["event_type"] == "question_asked"]
    assert len(asked) == 1 and asked[0]["id"] == item["id"]
    assert asked[0]["payload"]["actor"]["kind"] == "manager" and asked[0]["payload"]["questions"][0]["id"] == "target"
    assert "stopped" not in [e["event_type"] for e in timeline]
    detail = chat("GET", f"/factories/{WIDGETS}/line-runs/{CHAT}")[1]
    assert (detail["status"], detail["line_name"]) == ("running", None)
    record = chat.calls()[0]
    assert (record["kind"], record["ok"], record["status"]) == ("write", True, 201)
    assert record["effect"] == {"line_run": CHAT, "question": item["id"], "event": "question_asked"}


def test_s1_a_question_still_stops_an_active_run_of_a_line(chat, chat_world):
    running = run_id(chat_world, "0101")
    assert chat("POST", questions(running), batch())[0] == 201
    assert chat("GET", f"/factories/{WIDGETS}/line-runs/{running}")[1]["status"] == "stopped"


# --- S2: errors change nothing -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "status", "code", "hint"),
    [
        ({"questions": ["Which target?"]}, 400, "INVALID_INPUT", None),
        (batch() | {"questions": [{**batch()["questions"][0], "kind": "text"}]}, 422, "VALIDATION_ERROR", "questions.0.kind: Input should be 'single_choice' or 'multi_choice'"),
        (
            {"questions": [{**batch()["questions"][0], "options": [{"id": f"o{i}", "label": f"O{i}"} for i in range(9)]}]},
            422,
            "VALIDATION_ERROR",
            "questions.0.options: List should have at most 8 items after validation, not 9",
        ),
        (
            {"questions": [{**batch()["questions"][0], "options": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]}]},
            422,
            "VALIDATION_ERROR",
            "questions.0: Value error, Option ids must be unique",
        ),
        (batch(stage_name="review"), 422, "VALIDATION_ERROR", "Tenant agent chats have no stages"),
    ],
)
def test_s2_a_rejected_question_is_web_apis_error_and_changes_nothing(chat, body, status, code, hint):
    before = copy.deepcopy(chat.state.world)
    got, error = chat("POST", questions(), body)
    assert (got, error["code"]) == (status, code)
    if hint:
        assert error["hint"] == hint
    assert chat.state.world == before
    record = chat.calls()[-1]
    assert (record["kind"], record["ok"]) == ("write", False) and "effect" not in record
    assert chat("GET", f"/factories/{WIDGETS}/line-runs/{CHAT}")[1]["status"] == "running"


def test_s2_the_check_order_is_body_then_run_then_stage(chat):
    missing = "00000000-0000-4000-8000-000000000000"
    assert chat("POST", questions(missing), batch(stage_name="review"))[0] == 404  # an unknown run wins over the stage check
    assert chat("POST", questions(missing), {"questions": ["x"]})[0] == 400  # a bad body wins over the run lookup
    status, error = chat("POST", questions("not-a-run"), batch())
    assert (status, error["code"]) == (422, "VALIDATION_ERROR") and error["hint"].startswith("path.run_id: Input should be a valid UUID")


def test_s2_the_same_batch_twice_returns_the_first_event_and_records_nothing_new(chat):
    first = chat("POST", questions(), batch())[1]
    count = len(events(chat))
    status, again = chat("POST", questions(), batch())
    assert status == 201 and again["id"] == first["id"]
    assert len(events(chat)) == count
    assert "event" not in chat.calls()[-2]["effect"]


def test_s2_a_cancelled_chat_still_takes_a_question_but_a_cancelled_line_run_does_not(chat, chat_world):
    """web-api's `controllable_line_run_for_update(allow_conversation=True)` returns a run with no line before the cancelled check."""
    assert chat("POST", questions(CANCELLED_CHAT), batch())[0] == 201
    assert chat("GET", f"/factories/{WIDGETS}/line-runs/{CANCELLED_CHAT}")[1]["status"] == "cancelled"
    status, error = chat("POST", questions(run_id(chat_world, "0601")), batch())
    assert (status, error["code"]) == (409, "INVALID_REQUEST")


def test_s2_a_cli_caller_is_still_refused_on_the_chat(store, http, chat_world):
    cli = seeded_islo(store, http, chat_world)
    status, error = cli("POST", questions(), batch())
    assert (status, error["code"]) == (403, "ACCESS_DENIED")
    assert cli("POST", questions(), batch(stage_name="review"))[0] == 403  # the actor check comes before the stage check


# --- S3: the owning factory ----------------------------------------------------------------------------------------


def test_s3_the_factory_resolves_by_key_and_by_id_and_an_unknown_one_is_a_404(chat):
    by_key, by_id = chat("GET", "/factories/widgets")[1], chat("GET", f"/factories/{WIDGETS}")[1]
    assert by_key == by_id and (by_key["key"], by_key["id"]) == ("widgets", WIDGETS)
    status, error = chat("GET", "/factories/missing")
    assert (status, error["code"], error["message"]) == (404, "RESOURCE_NOT_FOUND", "Requested resource not found")


# --- S4: bounded run discovery -------------------------------------------------------------------------------------


def listed(call, path, **query):
    from urllib.parse import urlencode

    status, data = call("GET", path + "?" + urlencode(query, doseq=True))
    assert status == 200, data
    return data


@pytest.mark.parametrize("path", ["/factories/-/line-runs", f"/factories/{WIDGETS}/line-runs"])
def test_s4_a_chat_run_is_never_listed_but_line_runs_of_every_status_are(chat, chat_world, path):
    ids = [r["id"] for r in listed(chat, path, limit=200)["items"]]
    assert CHAT not in ids and CANCELLED_CHAT not in ids
    assert {run_id(chat_world, "0101"), run_id(chat_world, "0601"), run_id(chat_world, "0901")} <= set(ids)
    assert all(r["line_name"] for r in listed(chat, path, limit=200)["items"])


def test_s4_every_q_must_match_and_total_comes_only_when_asked(chat, chat_world):
    running = run_id(chat_world, "0101")
    page = listed(chat, "/factories/-/line-runs", q="acme/widgets#42", line_name="review", limit=20, sort="-created_at")
    assert [r["id"] for r in page["items"]] == [running] and "total" not in page and page["next_cursor"] is None
    assert listed(chat, "/factories/-/line-runs", q=["acme/widgets#42", "no-such-term"])["items"] == []
    assert listed(chat, "/factories/-/line-runs", q="acme/widgets#42", include="total")["total"] == 1


def test_s4_a_cursor_keeps_walking_until_null_and_is_bound_to_its_sort(chat):
    seen, cursor, pages = [], None, 0
    while True:
        page = listed(chat, "/factories/-/line-runs", limit=1, sort="-created_at", **({"cursor": cursor} if cursor else {}))
        seen += [r["id"] for r in page["items"]]
        cursor, pages = page["next_cursor"], pages + 1
        if cursor is None:
            break
        assert pages < 50
    everything = [r["id"] for r in listed(chat, "/factories/-/line-runs", limit=200, sort="-created_at")["items"]]
    assert seen == everything and len(set(seen)) == len(seen)
    first = listed(chat, "/factories/-/line-runs", limit=1, sort="-created_at")["next_cursor"]
    status, error = chat("GET", f"/factories/-/line-runs?limit=1&sort=-asked_at&cursor={first}")
    assert (status, error["code"], error["hint"]) == (400, "INVALID_INPUT", "Invalid cursor")


def test_s4_an_unknown_sort_is_a_400_and_asked_at_is_allowed(chat):
    assert listed(chat, "/factories/-/line-runs", sort="-asked_at")["items"]
    status, error = chat("GET", "/factories/-/line-runs?sort=-bogus")
    assert (status, error["code"]) == (400, "INVALID_INPUT") and error["hint"].startswith("Invalid sort field: 'bogus'.")


# --- S5: inspect runs ----------------------------------------------------------------------------------------------


def test_s5_the_chat_run_is_readable_with_no_line_and_no_stages(chat):
    detail = chat("GET", f"/factories/{WIDGETS}/line-runs/{CHAT}")[1]
    assert (detail["id"], detail["line_name"], detail["status"], detail["stages"]) == (CHAT, None, "running", [])
    # web-api's `LineRunDetail` makes both nullable and leaves them null with no line; the fake must not invent an empty version
    assert (detail["line_version_id"], detail["line_version"]) == (None, None)
    assert [e["event_type"] for e in events(chat)] == ["run_started"]


def test_s5_a_failed_runs_stage_output_is_visible_and_a_job_run_id_is_not_a_line_run(chat, chat_world):
    failed = chat("GET", f"/factories/{WIDGETS}/line-runs/{run_id(chat_world, '0901')}")[1]
    assert failed["status"] == "failed" and any(s["status"] == "failed" for s in failed["stages"])
    job_run = chat_world["job_runs"][0]["id"]
    for missing in (job_run, "00000000-0000-4000-8000-000000000000"):
        status, error = chat("GET", f"/factories/{WIDGETS}/line-runs/{missing}")
        assert (status, error["code"]) == (404, "RESOURCE_NOT_FOUND")


# --- S6: Agents ----------------------------------------------------------------------------------------------------


def test_s6_agent_list_walks_newest_first_to_a_null_cursor(chat):
    first = listed(chat, f"/factories/{WIDGETS}/agents", limit=2)
    assert [a["id"] for a in first["items"]] == [LINTER, ENGINEER] and first["next_cursor"] and set(first) == {"items", "next_cursor"}
    rest = listed(chat, f"/factories/{WIDGETS}/agents", limit=2, cursor=first["next_cursor"])
    assert [a["id"] for a in rest["items"]] == [REVIEWER] and rest["next_cursor"] is None
    assert [a["id"] for a in listed(chat, f"/factories/{WIDGETS}/agents", limit=200, sort="created_at")["items"]] == [REVIEWER, ENGINEER, LINTER]
    assert [a["name"] for a in listed(chat, f"/factories/{WIDGETS}/agents", type="script")["items"]] == ["linter"]


def test_s6_an_agent_has_the_keys_its_type_has(chat):
    reviewer = chat("GET", f"/factories/{WIDGETS}/agents/reviewer")[1]
    assert set(reviewer) == {"id", "name", "description", "icon", "color", "type", "machine", "harness", "model", "model_provider", "prompt", "effort", "knowledge", "skills", "mcp"}
    assert (reviewer["type"], reviewer["skills"], reviewer["knowledge"][0]["slug"]) == ("prompt", ["code-review"], "review-guide")
    assert "read-only" in reviewer["prompt"] and reviewer["mcp"] == [] and reviewer["effort"] is None  # unset in the world, null as web-api's default
    assert chat("GET", f"/factories/{WIDGETS}/agents/engineer")[1]["model_provider"] is None
    linter = chat("GET", f"/factories/{WIDGETS}/agents/linter")[1]
    assert linter == {"id": LINTER, "name": "linter", "description": None, "icon": "check", "color": "gray", "type": "script", "machine": "small", "commands": ["make lint"]}
    listed_reviewer = next(a for a in listed(chat, f"/factories/{WIDGETS}/agents")["items"] if a["name"] == "reviewer")
    assert listed_reviewer == reviewer
    assert chat("GET", "/factories/widgets/agents/reviewer")[1] == reviewer  # the factory by key reaches the same agent


@pytest.mark.parametrize(
    ("path", "status", "code", "hint"),
    [
        (f"/factories/{WIDGETS}/agents/missing", 404, "RESOURCE_NOT_FOUND", None),
        (f"/factories/{WIDGETS}/agents/{REVIEWER}", 404, "RESOURCE_NOT_FOUND", None),
        ("/factories/missing/agents", 404, "RESOURCE_NOT_FOUND", None),
        (f"/factories/{WIDGETS}/agents?sort=-bogus", 400, "INVALID_INPUT", "Invalid sort field: 'bogus'. Allowed: ['created_at']"),
        (f"/factories/{WIDGETS}/agents?type=bogus", 422, "VALIDATION_ERROR", "query.type: Input should be 'prompt', 'script' or 'decision'"),
        (f"/factories/{WIDGETS}/agents?limit=0", 422, "VALIDATION_ERROR", "query.limit: Input should be greater than or equal to 1"),
        (f"/factories/{WIDGETS}/agents?limit=201", 422, "VALIDATION_ERROR", "query.limit: Input should be less than or equal to 200"),
        (f"/factories/{WIDGETS}/agents?cursor=nonsense", 400, "INVALID_INPUT", "Invalid cursor"),
        ("/factories/missing/agents?type=bogus", 422, "VALIDATION_ERROR", None),  # the query is checked before the factory
        ("/factories/missing/agents?sort=-bogus", 404, "RESOURCE_NOT_FOUND", None),  # the factory before the sort
    ],
)
def test_s6_agent_errors_are_web_apis(chat, path, status, code, hint):
    got, error = chat("GET", path)
    assert (got, error["code"]) == (status, code)
    if hint:
        assert error["hint"] == hint


def test_s6_an_agent_cursor_is_bound_to_its_sort(chat):
    cursor = listed(chat, f"/factories/{WIDGETS}/agents", limit=1)["next_cursor"]
    status, error = chat("GET", f"/factories/{WIDGETS}/agents?limit=1&sort=created_at&cursor={cursor}")
    assert (status, error["hint"]) == (400, "Invalid cursor")


def test_s6_a_world_without_agents_is_a_gap_not_an_empty_list(store, http, chat_world):
    bare = seeded_islo(store, http, {key: value for key, value in chat_world.items() if key != "agents"})
    for path in (f"/factories/{WIDGETS}/agents", f"/factories/{WIDGETS}/agents/reviewer"):
        status, data = bare("GET", path)
        assert status == 404 and bare.calls()[-1]["kind"] == "unsupported", (path, data)


@pytest.mark.parametrize(
    ("agents", "problem"),
    [
        ({}, "agents must be an array of objects"),
        ([{"id": "a", "name": "x", "type": "prompt"}], "an agent needs an id, a factory_id and a name"),
        ([{"id": "a", "factory_id": WIDGETS, "name": "x", "type": "robot"}], "an agent's type must be prompt, script or decision"),
        ([{"id": "a", "factory_id": WIDGETS, "name": "x", "type": "script"}, {"id": "b", "factory_id": WIDGETS, "name": "x", "type": "script"}], "agent names must be unique within a factory"),
    ],
)
def test_s6_the_seed_checks_the_agents_key(store, http, chat_world, agents, problem):
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    body = json.dumps({**chat_world, "agents": agents}).encode()
    request = Request(http + "/_doubleagent/seed", body, {"X-Doubleagent-Control-Token": "control", "Content-Type": "application/json"})
    with pytest.raises(HTTPError) as raised:
        urlopen(request, timeout=5)
    assert raised.value.code == 422 and problem in json.load(raised.value)["message"]
    assert not store.runs


# --- S7: ask ---------------------------------------------------------------------------------------------------------


def ask(call, run, message="Please also check the footer."):
    return call("POST", f"/factories/{WIDGETS}/line-runs/{run}/ask", {"message": message})


def test_s7_an_ask_on_a_running_run_is_accepted_and_persisted(chat, chat_world):
    running = run_id(chat_world, "0101")
    status, detail = ask(chat, running)
    assert (status, detail["id"], detail["status"]) == (202, running, "running")
    sent = [e["payload"] for e in events(chat, running) if e["event_type"] == "user_message"]
    assert sent == [{"text": "Please also check the footer.", "channel": "api"}]
    assert chat.calls()[0]["effect"] == {"line_run": running, "event": "user_message"}


def test_s7_only_a_cancelled_run_is_closed_to_an_ask(chat, chat_world):
    """web-api's `ask_block` refuses a cancelled run only; a finished run's manager still takes the message."""
    for suffix in ("0102", "0901"):
        done = run_id(chat_world, suffix)
        before = chat("GET", f"/factories/{WIDGETS}/line-runs/{done}")[1]["status"]
        assert ask(chat, done)[0] == 202
        assert chat("GET", f"/factories/{WIDGETS}/line-runs/{done}")[1]["status"] == before
    cancelled = run_id(chat_world, "0601")
    before = copy.deepcopy(chat.state.world)
    status, error = ask(chat, cancelled)
    assert (status, error["code"], error["message"], error["hint"]) == (
        409,
        "INVALID_REQUEST",
        f"Line run {cancelled} for line 'implement' is cancelled",
        "Start a new run of 'implement'; do not ask this run.",
    )
    assert chat.state.world == before
    status, error = ask(chat, CANCELLED_CHAT)
    assert (status, error["message"]) == (409, f"Line run {CANCELLED_CHAT} for line 'tenant agent chat' is cancelled")


def test_s7_an_ask_on_an_unknown_run_is_a_404(chat):
    status, error = ask(chat, "00000000-0000-4000-8000-000000000000")
    assert (status, error["code"]) == (404, "RESOURCE_NOT_FOUND")
    assert chat.calls()[-1]["kind"] == "write"


# --- S8: start a line run ------------------------------------------------------------------------------------------


def test_s8_a_started_run_is_found_by_status_and_by_a_q_search(chat):
    body = {"name": "Review acme/widgets#7", "params": {"task": "Review https://github.com/acme/widgets/pull/7"}}
    status, started = chat("POST", f"/factories/{WIDGETS}/lines/implement/runs", body)
    assert (status, started["status"], started["name"]) == (202, "pending", "Review acme/widgets#7")
    assert chat("GET", f"/factories/{WIDGETS}/line-runs/{started['id']}")[1]["id"] == started["id"]
    assert started["id"] in [r["id"] for r in listed(chat, "/factories/-/line-runs", q="acme/widgets#7")["items"]]


def test_s8_a_rejected_start_creates_nothing(chat):
    before = copy.deepcopy(chat.state.world)
    for path, body, status in (
        (f"/factories/{WIDGETS}/lines/implement/runs", {"params": {}}, 422),
        (f"/factories/{WIDGETS}/lines/implement/runs", {"params": {"task": "a", "bogus": "b"}}, 422),
        (f"/factories/{WIDGETS}/lines/nope/runs", {"params": {"task": "a"}}, 404),
    ):
        assert chat("POST", path, body)[0] == status
    assert chat.state.world == before


# --- S9: unsupported calls and isolation ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", [f"/factories/widgets/line-runs/{CHAT}/conversation", "/factories/widgets/knowledge"])
def test_s9_chat_only_reads_the_fake_lacks_are_loud_gaps(chat, path):
    status, data = chat("GET", path)
    assert status == 404 and data == {"detail": "Not Found"}
    record = chat.calls()[-1]
    assert (record["tool"], record["kind"]) == ("islo", "unsupported")


def test_s9_a_question_and_an_ask_in_one_run_are_not_seen_by_another(store, http, chat_world):
    first = seeded_islo(store, http, chat_world, questions_actor="manager")
    second = seeded_islo(store, http, chat_world, questions_actor="manager")
    assert first("POST", questions(), batch())[0] == 201
    assert ask(first, CHAT)[0] == 202
    assert [e["event_type"] for e in events(second)] == ["run_started"]
    assert "question_asked" in [e["event_type"] for e in events(first)]
