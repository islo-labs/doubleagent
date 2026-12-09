"""What `islo status [NAME]` reads: integrations, the plan, compute regions and sandboxes. All of it is read-only."""

import base64
import copy
import json

import pytest

from islo.account import SANDBOX_SHAPE
from islo.fixtures import build
from tests.test_islo import claims, fresh_run, seed, send

SANDBOX = {"name": "eval-sandbox", "image": "islo-runner:latest", "created_by": "acme-evals-bot"}
STATUS_READS = ["/integrations", "/tenants/subscription", "/tenants/regions", "/sandboxes", "/sandboxes/eval-sandbox", "/sandboxes/eval-sandbox/shares"]


@pytest.fixture(scope="module")
def world():
    return {**build(), "sandboxes": [SANDBOX, {"name": "second", "status": "stopped", "spec": {"vcpus": 4}, "shares": [{"port": 3000, "url": "https://x.example"}]}]}


@pytest.fixture
def islo(store, http, world):
    token, run = fresh_run(store, http, world)

    def call(method, path, body=None, headers=None):
        status, data, _ = send(http, token, method, path, body, headers)
        return status, data

    call.token, call.run, call.state, call.http, call.world = token, run, run.services["islo"], http, world
    call.calls = lambda: [c for c in run.calls if c["tool"] == "islo"]
    return call


def test_every_status_read_is_accepted_logged_as_a_read_and_changes_nothing(islo):
    before = copy.deepcopy(islo.state.world)
    for path in STATUS_READS:
        assert islo("GET", path)[0] == 200, path
    assert islo.state.world == before
    records = islo.calls()
    assert [c["route"] for c in records] == ["/integrations", "/tenants/subscription", "/tenants/regions", "/sandboxes", "/sandboxes/{name}", "/sandboxes/{name}/shares"]
    assert all((c["kind"], c["write"], c["ok"], "effect" not in c) == ("read", False, True, True) for c in records)


def test_the_tenant_is_fixed_and_neutral_whatever_the_world(islo, store, http):
    assert islo("GET", "/tenants/subscription")[1] == {"plan": "team", "status": "active"}
    github = next(i for i in islo("GET", "/integrations")[1]["integrations"] if i["provider"] == "github")
    assert (github["connected"], github["level"], github["username"]) == (True, "tenant", "acme-evals-bot")
    assert [(i["provider"], i["connected"]) for i in islo("GET", "/integrations")[1]["integrations"]] == [("github", True), ("linear", False), ("slack", False)]
    other_token, _ = fresh_run(store, http, {"id": "elsewhere", "now": "2030-01-01T00:00:00Z"})
    assert send(http, other_token, "GET", "/tenants/subscription")[1] == {"plan": "team", "status": "active"}
    assert send(http, other_token, "GET", "/integrations")[1] == islo("GET", "/integrations")[1]


def test_the_region_points_back_at_this_service(islo):
    (region,) = islo("GET", "/tenants/regions")[1]["regions"]
    assert (region["key"], region["label"], region["is_default"]) == ("default", "Default", True)
    assert region["api_url"] == islo.http and region["ws_url"] == islo.http.replace("http", "ws", 1)


def test_sandboxes_are_the_worlds_with_defaults_and_a_status_filter(islo):
    page = islo("GET", "/sandboxes")[1]
    assert (page["total"], page["limit"], page["offset"]) == (2, 100, 0)
    first, second = page["items"]
    assert set(first) == set(SANDBOX_SHAPE) and first["name"] == "eval-sandbox"
    assert (first["status"], first["image"], first["spec"]) == ("running", "islo-runner:latest", {"vcpus": 2, "memory_mb": 2048, "disk_gb": 10})
    assert (second["status"], second["spec"]["vcpus"], second["spec"]["memory_mb"]) == ("stopped", 4, 2048)
    assert [s["name"] for s in islo("GET", "/sandboxes?status=stopped")[1]["items"]] == ["second"]
    assert [s["name"] for s in islo("GET", "/sandboxes?limit=1&offset=1")[1]["items"]] == ["second"]
    assert [s["name"] for s in islo("GET", "/sandboxes?created_by=me")[1]["items"]] == ["eval-sandbox", "second"]


def test_a_sandbox_and_its_shares(islo):
    assert islo("GET", "/sandboxes/eval-sandbox")[1] == islo("GET", "/sandboxes")[1]["items"][0]
    assert islo("GET", "/sandboxes/eval-sandbox/shares") == (200, [])
    assert islo("GET", "/sandboxes/second/shares") == (200, [{"port": 3000, "url": "https://x.example"}])
    for path in ("/sandboxes/nope", "/sandboxes/nope/shares"):
        status, error = islo("GET", path)
        assert (status, error["code"], error["message"]) == (404, "SANDBOX_NOT_FOUND", "Sandbox 'nope' not found"), path


def test_sandbox_ids_are_deterministic_and_do_not_move_with_writes(islo, store, http, world):
    before = islo("GET", "/sandboxes/eval-sandbox")[1]
    islo("POST", f"/factories/{world['factories'][0]['id']}/lines/implement/runs", {"params": {"task": "a"}})
    assert islo("GET", "/sandboxes/eval-sandbox")[1] == before
    token, _ = fresh_run(store, http, world)
    assert send(http, token, "GET", "/sandboxes/eval-sandbox")[1]["id"] == before["id"]


def test_a_world_with_no_sandboxes_lists_none(store, http):
    token, _ = fresh_run(store, http, build())
    assert send(http, token, "GET", "/sandboxes")[1] == {"items": [], "total": 0, "limit": 100, "offset": 0}


def test_a_sandbox_path_with_too_many_segments_is_an_unsupported_route(islo):
    status, error = islo("GET", "/sandboxes/a/b/c")
    assert (status, error) == (404, {"detail": "Not Found"}) and islo.calls()[-1]["kind"] == "unsupported"
    assert islo("PUT", "/sandboxes/eval-sandbox", {})[0] == 404


def test_the_session_token_expires_ten_years_after_the_worlds_now_and_names_the_tenant(islo):
    session = send(islo.http, "", "POST", "/auth/token", {"access_key": islo.token})[1]["session_token"]
    claim = claims(session)
    assert (claim["tenant_name"], claim["dct"]) == ("acme-evals", "acme-evals")
    assert claim["exp"] - claim["iat"] == 3650 * 86400
    assert base64.urlsafe_b64decode(session.split(".")[1] + "==")


def test_the_status_calls_are_only_the_ones_islo_status_makes_and_never_write(islo, store, http):
    seeded = seed(http, {"islo": copy.deepcopy(islo.world)})
    token, run = seeded["run_token"], store.get(seeded["run_id"])
    for path in STATUS_READS:
        send(http, token, "GET", path)
    assert not any(c["write"] for c in run.calls) and {c["kind"] for c in run.calls} == {"read"}
    assert json.dumps(run.services["islo"].world, sort_keys=True) == json.dumps(islo.world, sort_keys=True)
