"""S7: delegate to a running run (`islo factory line-run ask RUN --message M`). A write; a cancelled run is closed, an unknown one is a 404.

On `real` this needs approved scratch runs; without them the tests fail closed (WRITE_NOT_APPROVED).
"""

import json

from contract.islo_chat.conftest import api_error, cli_error, live_grounded, source_grounded

MESSAGE = "Please also check the footer."
MISSING = "00000000-0000-4000-8000-00000000dead"


@source_grounded("src/factory/services/messages.py:ask_line_manager", "src/lines/commands_router.py:ask_scoped_factory_line_run (202)")
def test_s7_an_ask_on_a_running_run_is_accepted_and_persisted(target):
    run = target.write("open_run")
    result = target.islo("factory", "line-run", "ask", run, "--message", MESSAGE, "-o", "json")
    assert result.code == 0, result.stderr.strip()[:300]
    assert result.json()["id"] == run
    sent = [e["payload"] for e in target.events(run) if e["event_type"] == "user_message"]
    assert {"text": MESSAGE, "channel": "api"} in sent, "a separate read finds the message"
    assert target.run(run)["status"] == "running"


@source_grounded("src/factory/services/messages.py:_open_line_run_for_ask", "src/lines/services/run_outcomes.py:ask_block")
def test_s7_a_cancelled_run_is_a_409_and_unchanged(target):
    run = target.write("cancelled_run")
    before = [e["id"] for e in target.events(run)]
    body = cli_error(target.islo("factory", "line-run", "ask", run, "--message", MESSAGE, "-o", "json"))
    assert body["code"] == "INVALID_REQUEST" and body["message"].startswith(f"Line run {run} for line '") and body["message"].endswith("' is cancelled")
    assert body["hint"].startswith("Start a new run of '")
    assert [e["id"] for e in target.events(run)] == before and target.run(run)["status"] == "cancelled"


@live_grounded
def test_s7_an_ask_on_an_unknown_run_is_a_404(target):
    target.write("open_run")
    result = target.islo("api", "--include", "-X", "POST", f"/factories/{target.factory_id()}/line-runs/{MISSING}/ask", "--input", "-", stdin=json.dumps({"message": MESSAGE}))
    status, body = api_error(result)
    assert (status, body["code"]) == (404, "RESOURCE_NOT_FOUND")
