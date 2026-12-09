"""Behavior the Islo service takes from the real API (ISL-2861 read QA), on a synthetic world with no tenant data."""

import copy
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

FACTORY = "aaaaaaaa-0000-4000-8000-000000000001"
RUNS = [f"bbbbbbbb-0000-4000-8000-{n:012d}" for n in range(1, 8)]
JOB_RUN, COMMAND, MISSING = "cccccccc-0000-4000-8000-000000000001", "dddddddd-0000-4000-8000-000000000001", "eeeeeeee-0000-4000-8000-000000000001"
STAMP = "2026-02-01T00:00:{:02d}Z"


def line_run(n: int, status: str, **extra) -> dict:
    done = status in ("succeeded", "failed", "cancelled", "stopped")
    return {
        "id": RUNS[n],
        "factory_id": FACTORY,
        "line_name": "build",
        "name": f"build {n}",
        "status": status,
        "created_at": STAMP.format(n),
        "started_at": STAMP.format(n),
        "completed_at": STAMP.format(n + 30) if done else None,
        "error_message": None,
        "trigger": {"source": "manual", "provider": None, "event_name": None, "delivery_id": None, "payload": {}},
        "stages": [{"stage_name": "a", "status": status if done else "running", "outcome": status if done else None}],
        "artifacts": [],
        **extra,
    }


def world() -> dict:
    manifest = {"line": {"name": "build"}, "stages": [{"id": "a", "agent": "worker"}], "transitions": [{"from": "a", "to": "b"}], "trigger": {"type": "manual"}}
    return {
        "id": "fidelity",
        "now": "2026-02-01T01:00:00Z",
        "factories": [{"id": FACTORY, "key": "main", "name": "Main", "status": "active", "created_at": STAMP.format(0), "updated_at": STAMP.format(0)}],
        "lines": [{"id": "ffffffff-0000-4000-8000-000000000001", "factory_id": FACTORY, "name": "build", "created_at": STAMP.format(0), "latest_version": {"manifest": manifest}}],
        "line_runs": [line_run(0, "running"), line_run(1, "succeeded"), line_run(2, "failed"), line_run(3, "stopped"), line_run(4, "running"), line_run(5, "cancelled"), line_run(6, "succeeded")],
        "jobs": [
            {
                "id": "99999999-0000-4000-8000-000000000001",
                "factory_id": FACTORY,
                "name": "check",
                "created_at": STAMP.format(0),
                "latest_version": {"manifest": {"job": {"name": "check"}, "run": {"tasks": [{"name": "t", "steps": [{"action": "exec"}]}]}}},
            }
        ],
        "job_runs": [
            {
                "id": JOB_RUN,
                "factory_id": FACTORY,
                "job_name": "check",
                "status": "succeeded",
                "created_at": STAMP.format(1),
                "error_message": None,
                "completed_at": STAMP.format(5),
                "step_timeline": [{"compute_command_id": COMMAND}],
            }
        ],
        "command_events": {COMMAND: {"action": "exec", "success": True, "result": {"type": "exec"}}},
    }


def serve(http, world):
    seed = Request(http + "/_doubleagent/seed", json.dumps(copy.deepcopy(world)).encode(), {"X-Doubleagent-Control-Token": "control", "Content-Type": "application/json"})
    with urlopen(seed, timeout=5) as response:
        token = json.load(response)["run_token"]

    def get(path, headers=None):
        request = Request(http + path, headers={"Authorization": "Bearer " + token, "X-Doubleagent-Run-Token": token, **(headers or {})})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response), response.headers
        except HTTPError as exc:
            return exc.code, json.load(exc), exc.headers

    return get


@pytest.fixture
def islo(http):
    return serve(http, world())


def test_a_null_the_world_sets_stays_null(islo):
    status, run, _ = islo(f"/factories/main/line-runs/{RUNS[0]}")
    assert status == 200 and run["completed_at"] is None and run["error_message"] is None and run["stages"][0]["outcome"] is None
    _, listed, _ = islo("/factories/main/line-runs?limit=1&sort=created_at")
    assert listed["items"][0]["completed_at"] is None
    _, job_run, _ = islo(f"/factories/main/jobs/check/runs/{JOB_RUN}")
    assert job_run["error_message"] is None


def test_a_key_the_world_leaves_out_is_still_filled_with_a_typed_default(http):
    sparse = world()
    del sparse["job_runs"][0]["error_message"]
    assert serve(http, sparse)(f"/factories/main/jobs/check/runs/{JOB_RUN}")[1]["error_message"] == ""


def test_a_manifest_is_served_as_the_world_wrote_it(islo):
    _, line, _ = islo("/factories/main/lines/build")
    assert line["latest_version"]["manifest"]["transitions"] == [{"from": "a", "to": "b"}]
    assert line["latest_version"]["manifest"]["stages"] == [{"id": "a", "agent": "worker"}]
    assert islo(f"/factories/main/line-runs/{RUNS[0]}")[1]["line_version"]["manifest"]["transitions"] == [{"from": "a", "to": "b"}]


@pytest.mark.parametrize(
    "path, hint",
    [
        ("/factories/main/line-runs?limit=0", "query.limit: Input should be greater than or equal to 1"),
        ("/factories/main/line-runs?limit=201", "query.limit: Input should be less than or equal to 200"),
        ("/factories/main/line-runs?limit=x", "query.limit: Input should be a valid integer, unable to parse string as an integer"),
        ("/factories/-/lines?limit=0", "query.limit: Input should be greater than or equal to 1"),
        ("/factories/main/jobs?limit=201", "query.limit: Input should be less than or equal to 200"),
        (f"/factories/main/line-runs/{RUNS[0]}/events?limit=0", "query.limit: Input should be greater than or equal to 1"),
        (f"/factories/main/line-runs/{RUNS[0]}/events?limit=501", "query.limit: Input should be less than or equal to 500"),
    ],
)
def test_a_limit_out_of_bounds_is_a_422_with_the_parameter_named(islo, path, hint):
    status, error, _ = islo(path)
    assert status == 422 and error["code"] == "VALIDATION_ERROR" and error["message"] == "Invalid request parameters" and error["hint"] == hint


def test_a_limit_of_the_most_a_route_takes_is_served(islo):
    assert islo("/factories/main/line-runs?limit=200")[0] == 200
    assert islo(f"/factories/main/line-runs/{RUNS[0]}/events?limit=500")[0] == 200


def test_sort_and_cursor_errors_read_as_the_real_ones(islo):
    status, error, _ = islo("/factories/main/line-runs?sort=-bogus")
    assert status == 400 and error["code"] == "INVALID_INPUT" and error["message"] == "Invalid input"
    assert error["hint"] == "Invalid sort field: 'bogus'. Allowed: ['created_at', 'started_at', 'completed_at', 'stopped_at', 'asked_at']"
    for path in ("/factories/main/line-runs?cursor=garbage", f"/factories/main/line-runs/{RUNS[0]}/events?cursor=garbage"):
        status, error, _ = islo(path)
        assert (status, error["code"], error["message"], error["hint"]) == (400, "INVALID_INPUT", "Invalid input", "Invalid cursor")


@pytest.mark.parametrize(
    "path, param",
    [
        ("/factories/main/line-runs/{}", "run_id"),
        ("/factories/main/line-runs/{}/events", "run_id"),
        ("/factories/main/jobs/check/runs/{}", "run_id"),
        ("/job-runs/{}", "run_id"),
        ("/factories/main/job-runs/{}", "run_id"),
        ("/compute-events/{}", "command_id"),
    ],
)
@pytest.mark.parametrize(
    "value, problem",
    [
        ("abc", "invalid length: expected length 32 for simple format, found 3"),
        ("1234567890123456789012345678901234", "invalid length: expected length 32 for simple format, found 34"),
        ("00000000-0000-4000-8000", "invalid group count: expected 5, found 4"),
        ("00000000-0000-4000-8000-00000000000", "invalid group length in group 4: expected 12, found 11"),
        ("00000000-0000-4000-8000-0000000000000", "invalid group length in group 4: expected 12, found 13"),
        ("00000000-0000-4000-8000-00000000000z", "invalid character: expected an optional prefix of `urn:uuid:` followed by [0-9a-fA-F-], found `z` at 36"),
        ("not-a-uuid", "invalid character: expected an optional prefix of `urn:uuid:` followed by [0-9a-fA-F-], found `n` at 1"),
    ],
)
def test_a_malformed_uuid_in_the_path_is_a_422_before_anything_is_looked_up(islo, path, param, value, problem):
    status, error, _ = islo(path.format(value))
    assert status == 422 and error["code"] == "VALIDATION_ERROR"
    assert error["hint"] == f"path.{param}: Input should be a valid UUID, {problem}"


def test_every_uuid_form_the_real_parser_takes_is_looked_up_instead(islo):
    for value in (MISSING, MISSING.replace("-", ""), "urn:uuid:" + MISSING, MISSING.upper()):
        assert islo(f"/job-runs/{value}")[0] == 404, value


def test_a_bare_array_list_is_cut_at_the_limit_with_no_cursor_or_total(http):
    many = world()
    many["lines"] = [{**many["lines"][0], "id": f"ffffffff-0000-4000-8000-{n:012d}", "name": f"line-{n:03d}"} for n in range(60)]
    many["jobs"] = [{**many["jobs"][0], "id": f"99999999-0000-4000-8000-{n:012d}", "name": f"job-{n:03d}"} for n in range(60)]
    get = serve(http, many)
    for kind in ("lines", "jobs"):
        base = f"/factories/main/{kind}"
        assert len(get(base)[1]) == 50
        assert [i["name"] for i in get(base + "?limit=3&offset=2")[1]] == [f"{kind[:-1]}-{n:03d}" for n in (2, 3, 4)]
        assert len(get(base + "?limit=200")[1]) == 60
        assert get(base + "?offset=-1")[1]["hint"] == "offset must be non-negative"
        assert get(base + "?offset=x")[1]["hint"] == "offset must be an integer"


def test_runs_with_the_same_sort_value_keep_the_id_order_the_direction_names(islo):
    ascending = [i["id"] for i in islo("/factories/main/line-runs?sort=stopped_at&limit=200")[1]["items"]]
    descending = [i["id"] for i in islo("/factories/main/line-runs?sort=-stopped_at&limit=200")[1]["items"]]
    assert ascending == sorted(ascending) and descending == sorted(descending, reverse=True)


def test_a_success_carries_the_request_id_header_as_an_error_does(islo):
    status, _, headers = islo("/factories/main/lines")
    assert status == 200 and headers["X-Request-ID"]
    assert islo("/factories/main/lines", {"X-Request-Id": "abc-1"})[2]["X-Request-ID"] == "abc-1"
    _, error, headers = islo(f"/factories/main/line-runs/{MISSING}")
    assert error["request_id"] == headers["X-Request-ID"]


def test_a_route_the_service_does_not_have_is_fastapis_not_found_not_an_islo_error(islo):
    status, error, headers = islo("/factories/main/nothing-here")
    assert (status, error) == (404, {"detail": "Not Found"}) and headers["X-Request-ID"]


def test_a_sandbox_that_does_not_exist_is_sandbox_not_found(islo):
    status, error, _ = islo("/sandboxes/gone")
    assert (status, error["code"], error["message"]) == (404, "SANDBOX_NOT_FOUND", "Sandbox 'gone' not found")


def test_a_stage_keeps_the_artifacts_the_world_gives_it(http):
    given = world()
    artifact = {"type": "pull_request", "title": "t", "url": "https://x.example/1", "provider": "github", "external_ref": {"kind": "pull_request", "number": 1}}
    given["line_runs"][1]["stages"] = [
        {"stage_name": "a", "status": "succeeded", "outcome": "succeeded", "artifacts": [artifact]},
        {"stage_name": "b", "status": "succeeded", "outcome": "succeeded", "artifacts": []},
    ]
    given["line_runs"][1]["artifacts"] = [artifact]
    run = serve(http, given)(f"/factories/main/line-runs/{RUNS[1]}")[1]
    assert [s["artifact_count"] for s in run["stages"]] == [1, 0] and run["stages"][0]["artifacts"][0]["title"] == "t"


def test_a_runs_limits_are_served_as_the_world_wrote_them(http):
    given = world()
    given["line_runs"][1]["limits"] = {"max_iterations": 20, "timeout": "24h"}
    run = serve(http, given)(f"/factories/main/line-runs/{RUNS[1]}")[1]
    assert run["limits"] == {"max_iterations": 20, "timeout": "24h"}


def test_an_artifacts_external_ref_has_the_keys_of_its_kind_and_provider(http):
    given = world()
    refs = {
        "linear_comment": {"type": "comment", "provider": "linear", "external_ref": {"kind": "comment", "id": "c1"}},
        "github_comment": {"type": "comment", "provider": "github", "external_ref": {"kind": "comment", "id": "c2"}},
        "knowledge": {"type": "knowledge_item", "provider": "islo", "external_ref": {"kind": "knowledge_item", "slug": "plan"}},
    }
    given["line_runs"][1]["artifacts"] = [{"title": name, **artifact} for name, artifact in refs.items()]
    listed = next(i for i in serve(http, given)("/factories/main/line-runs?limit=200")[1]["items"] if i["id"] == RUNS[1])
    found = {a["title"]: set(a["external_ref"]) for a in listed["artifacts"]}
    assert found["linear_comment"] == {"id", "identifier", "issue_id", "kind", "provider", "team"}
    assert found["github_comment"] == {"id", "kind", "node_id", "number", "owner", "provider", "repo"}
    assert found["knowledge"] == {"kind", "provider", "slug"}


def test_an_events_page_has_no_total_key_because_the_api_leaves_a_null_total_out(islo):
    page = islo(f"/factories/main/line-runs/{RUNS[0]}/events")[1]
    assert set(page) == {"items", "next_cursor"}
