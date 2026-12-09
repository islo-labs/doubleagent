"""Standalone protocol checks, without the legacy compatibility observer."""

import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from islo.fixtures import WIDGETS, build
from scripts.testing import running_server

RUN = "X-Doubleagent-Run-Token"
CONTROL = "X-Doubleagent-Control-Token"


def raw(url, path, *, token=None, control=None, vendor=None, body=None, method=None, header=RUN, headers=None):
    sent = {"Content-Type": "application/json", **(headers or {})}
    if token is not None:
        sent[header] = token
    if control is not None:
        sent[CONTROL] = control
    if vendor is not None:
        sent["Authorization"] = "Bearer " + vendor
    request = Request(url + path, json.dumps(body).encode() if body is not None else None, sent, method=method)
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.load(response), response.headers


def seed(url, world=None, control="control"):
    status, data, _ = raw(url, "/_doubleagent/seed", control=control, body=world or build())
    assert status == 201, data
    return data


def exchange(url, run, **kwargs):
    return raw(url, "/auth/token", token=run["run_token"], body={"access_key": run["run_token"]}, **kwargs)


def test_isolation_session_auth_and_reset():
    with running_server() as server:
        url = server.base_url
        first, second = seed(url), seed(url)
        assert first["run_id"] != second["run_id"] and first["run_token"] != second["run_token"]
        token, other = first["run_token"], second["run_token"]
        status, session, _ = exchange(url, first)
        assert status == 200
        jwt = session["session_token"]
        path = f"/factories/{WIDGETS}/lines/implement/runs"
        status, created, _ = raw(url, path, token=token, vendor=jwt, body={"params": {"task": "Check isolation"}})
        assert status == 202
        detail = f"/factories/{WIDGETS}/line-runs/{created['id']}"
        assert raw(url, detail, token=token, vendor=jwt)[1]["id"] == created["id"]
        assert raw(url, detail, token=other, vendor=other)[0] == 404
        assert raw(url, detail, token=other, vendor=jwt)[0] == 401
        assert raw(url, "/auth/token", token=other, body={"access_key": token})[0] == 401
        assert raw(url, "/_doubleagent/reset", control="wrong", body={"run_id": first["run_id"]})[0] == 401
        assert raw(url, detail, token=token, vendor=jwt)[0] == 200
        assert raw(url, "/_doubleagent/reset", control="control", body={"run_id": first["run_id"]})[0] == 200
        assert raw(url, detail, token=token, vendor=jwt)[0] == 401
        assert raw(url, "/factories", token=other, vendor=other)[0] == 200


def test_run_header_is_required_and_cannot_be_rescued_by_vendor_auth():
    with running_server() as server:
        url = server.base_url
        run = seed(url)
        token = run["run_token"]
        jwt = exchange(url, run)[1]["session_token"]
        for path, body in [("/factories", None), ("/auth/token", {"access_key": token})]:
            for selected in (None, "wrong"):
                assert raw(url, path, token=selected, vendor=jwt, body=body)[0] == 401
        assert raw(url, "/factories", token=token, vendor="wrong")[1]["code"] == "AUTH_REQUIRED"
        for key in (None, "wrong", jwt):
            assert raw(url, "/_doubleagent/health", control=key, vendor=token)[0] == 401
        assert raw(url, "/_doubleagent/health", control="control")[0] == 200
        assert raw(url, "/_doubleagent/calls", control="control")[0] == 404


def test_custom_gateway_header_original_host_paths_and_base_url():
    with running_server(run_token_header="X-Eval-Run", base_url="https://islo.example.test") as server:
        url = f"http://127.0.0.1:{server.server_port}"
        run = seed(url)
        token = run["run_token"]
        assert raw(url, "/factories", token=token, vendor=token)[0] == 401
        options = {"token": token, "vendor": token, "header": "X-Eval-Run"}
        for host in ("api.islo.dev", "control.islo.example", "localhost"):
            headers = {"X-Original-Host": host}
            assert raw(url, "/factories", **options, headers=headers)[0] == 200
            assert raw(url, "/tenants/subscription", **options, headers=headers)[0] == 200
            assert raw(url, "/users/me", **options, headers=headers)[:2] == (404, {"detail": "Not Found"})
        regions = raw(url, "/tenants/regions", **options)[1]["regions"]
        assert regions[0]["api_url"] == "https://islo.example.test"
        assert regions[0]["ws_url"] == "wss://islo.example.test"


def test_external_service_protocol():
    """The manifest's contract command exercises its actual process when supplied."""
    url = os.environ.get("DOUBLEAGENT_ISLO_URL")
    if not url:
        with running_server() as server:
            check_external(server.base_url, "control")
    else:
        check_external(url, os.environ.get("DA_CONTROL_TOKEN"))


def check_external(url, control):
    run = seed(url, control=control)
    try:
        assert exchange(url, run)[0] == 200
        assert raw(url, "/factories", token=run["run_token"], vendor=run["run_token"])[0] == 200
    finally:
        assert raw(url, "/_doubleagent/reset", control=control, body={"run_id": run["run_id"]})[0] == 200
