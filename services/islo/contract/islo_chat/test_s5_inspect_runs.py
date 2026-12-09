"""S5: inspect runs (`islo factory line-run status|stages|events`). Read-only.

A chat run (no line) is read through a named run: the fake's chat, or on `real` an approved scratch chat (`DA_CONTRACT_CHAT_RUN`).
"""

from contract.islo_chat.conftest import api_error, cli_error, live_grounded, source_grounded

MISSING = "00000000-0000-4000-8000-00000000dead"
UUID_HINT = "path.run_id: Input should be a valid UUID, invalid character: expected an optional prefix of `urn:uuid:` followed by [0-9a-fA-F-], found `n` at 1"


def newest(target, *filters):
    items = target.ok("factory", "line-run", "list", "--paged", *filters, "--limit", "1", "--sort", "-created_at", "-o", "json")["items"]
    assert items, f"no run for {filters}"
    return items[0]


@live_grounded
def test_s5_a_run_reads_back_its_status_stages_and_events(target):
    run = newest(target)
    detail = target.ok("factory", "line-run", "status", run["id"], "-o", "json")
    assert (detail["id"], detail["line_name"], detail["status"]) == (run["id"], run["line_name"], run["status"])
    assert {"line_version_id", "line_version", "stages", "run_params", "created_at"} <= set(detail)
    assert target.islo("factory", "line-run", "stages", run["id"]).code == 0
    events = target.ok("factory", "line-run", "events", run["id"], "-o", "json")
    items = events["items"] if isinstance(events, dict) else events
    assert items and all({"id", "event_type", "sequence", "payload", "created_at"} <= set(e) for e in items)
    sequences = [e["sequence"] for e in items]
    assert len(sequences) == len(set(sequences))


@live_grounded
def test_s5_a_failed_run_shows_what_failed(target):
    run = newest(target, "--status", "failed")
    detail = target.ok("factory", "line-run", "status", run["id"], "-o", "json")
    assert detail["status"] == "failed"
    assert detail["error_message"] or any(stage["status"] == "failed" for stage in detail["stages"])


@live_grounded
def test_s5_an_unknown_run_and_a_job_run_id_are_404s(target):
    factory = target.ok("factory", "current", "-o", "json")["factory"]["id"]
    job_run = next(
        (stage["job_run_id"] for run in target.ok("factory", "line-run", "list", "--paged", "--limit", "20", "-o", "json")["items"] for stage in run["stages"] if stage.get("job_run_id")),
        None,
    )
    assert job_run, "a listed run has a stage with a job run"
    for missing in (MISSING, job_run):
        assert cli_error(target.islo("factory", "line-run", "status", missing, "-o", "json"))["code"] == "RESOURCE_NOT_FOUND"
        status, body = api_error(target.islo("api", "--include", f"/factories/{factory}/line-runs/{missing}"))
        assert (status, body["code"]) == (404, "RESOURCE_NOT_FOUND")


@live_grounded
def test_s5_a_non_uuid_run_id_is_a_422(target):
    factory = target.ok("factory", "current", "-o", "json")["factory"]["id"]
    status, body = api_error(target.islo("api", "--include", f"/factories/{factory}/line-runs/not-a-run"))
    assert (status, body["code"], body["message"], body["hint"]) == (422, "VALIDATION_ERROR", "Invalid request parameters", UUID_HINT)


@source_grounded("src/lines/services/runs/detail.py:_line_run_detail")
def test_s5_a_chat_run_is_readable_with_no_line(target):
    chat = target.write("chat_run")
    factory = target.ok("factory", "current", "-o", "json")["factory"]["id"]
    detail = target.ok("api", f"/factories/{factory}/line-runs/{chat}")
    assert (detail["id"], detail["line_name"], detail["line_version_id"], detail["line_version"]) == (chat, None, None, None)
    assert detail["stages"] == []
    events = target.ok("factory", "line-run", "events", chat, "-o", "json")
    assert isinstance(events["items"] if isinstance(events, dict) else events, list)
