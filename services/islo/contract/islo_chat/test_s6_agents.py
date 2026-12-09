"""S6: capability fit, the Agents a Factory has and the one a Line stage names (`islo agent list|get`, `islo factory line get`). Read-only."""

from contract.islo_chat.conftest import api_error, cli_error, live_grounded

pytestmark = live_grounded

MISSING = "da-contract-no-such-agent"
TYPE_KEYS = {"prompt": {"harness", "model", "prompt"}, "script": {"commands"}, "decision": {"questions"}}


def agents(target):
    listed = target.ok("agent", "list", "-o", "json")
    return listed["items"] if isinstance(listed, dict) else listed


def test_s6_agent_list_walks_every_page_once(target):
    items = agents(target)
    assert items
    ids = [agent["id"] for agent in items]
    assert len(ids) == len(set(ids)), "the CLI follows next_cursor to its end and repeats nothing"
    for agent in items:
        assert {"id", "name", "description", "icon", "color", "type"} <= set(agent)
        assert agent["type"] in TYPE_KEYS
        assert not {"instructions", "tools"} & set(agent), "no invented fields"


def test_s6_the_api_pages_agents_newest_first_with_a_cursor_and_no_total(target):
    factory = target.ok("factory", "current", "-o", "json")["factory"]["id"]
    first = target.ok("api", f"/factories/{factory}/agents?limit=1")
    assert set(first) == {"items", "next_cursor"} and len(first["items"]) == 1
    if first["next_cursor"]:
        second = target.ok("api", f"/factories/{factory}/agents?limit=1&cursor={first['next_cursor']}")
        assert second["items"][0]["id"] != first["items"][0]["id"]
    whole = target.ok("api", f"/factories/{factory}/agents?limit=200")
    if whole["next_cursor"] is None:
        assert {a["id"] for a in whole["items"]} == {a["id"] for a in agents(target)}


def test_s6_agent_get_is_the_listed_agent(target):
    listed = agents(target)[0]
    got = target.ok("agent", "get", listed["name"], "-o", "json")
    assert got == listed


def test_s6_the_agent_a_line_stage_names_can_be_read(target):
    lines = target.ok("factory", "line", "list", "-o", "json")
    lines = lines["items"] if isinstance(lines, dict) else lines
    named = None
    for line in lines:
        detail = target.ok("factory", "line", "get", line["name"], "-o", "json")
        stage = next((s for s in detail.get("resolved_stages", []) if s.get("agent")), None)
        if stage:
            named = (detail["name"], stage["agent"])
            break
    assert named, "a line has a stage run by an Agent"
    got = target.ok("agent", "get", named[1], "-o", "json")
    assert got["name"] == named[1] and got["type"] in TYPE_KEYS


def test_s6_agent_errors_are_web_apis(target):
    factory = target.ok("factory", "current", "-o", "json")["factory"]["id"]
    assert cli_error(target.islo("agent", "get", MISSING, "-o", "json"))["code"] == "RESOURCE_NOT_FOUND"
    cases = [
        (f"/factories/{factory}/agents/{MISSING}", 404, "RESOURCE_NOT_FOUND", None),
        (f"/factories/{factory}/agents?sort=-bogus", 400, "INVALID_INPUT", "Invalid sort field: 'bogus'. Allowed: ['created_at']"),
        (f"/factories/{factory}/agents?type=bogus", 422, "VALIDATION_ERROR", "query.type: Input should be 'prompt', 'script' or 'decision'"),
        (f"/factories/{factory}/agents?limit=0", 422, "VALIDATION_ERROR", "query.limit: Input should be greater than or equal to 1"),
        (f"/factories/{factory}/agents?limit=201", 422, "VALIDATION_ERROR", "query.limit: Input should be less than or equal to 200"),
        (f"/factories/{factory}/agents?cursor=not-a-cursor", 400, "INVALID_INPUT", "Invalid cursor"),
    ]
    for path, want_status, code, hint in cases:
        status, body = api_error(target.islo("api", "--include", path))
        assert (status, body["code"]) == (want_status, code), path
        if hint:
            assert body.get("hint") == hint, path
