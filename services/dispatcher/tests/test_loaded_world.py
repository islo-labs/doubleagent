"""Preloaded fake-server contract, including explicit legacy authentication."""

import base64
import json
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from doubleagent.github.fixtures import build

from dispatcher.eval_server import create_server, digest, parse_args, read_control_token


@pytest.fixture
def loaded(tmp_path):
    github = build(tmp_path)
    linear = json.loads((Path(__file__).parents[2] / "linear/fixtures/example.json").read_text())
    fixture = {"services": {"github": github, "islo": {"id": "acme-islo"}, "linear": linear}}
    world = tmp_path / "world.json"
    world.write_text(json.dumps(fixture))
    token = tmp_path / "control"
    token.touch(mode=0o600)
    token.write_text("test-control")
    server = create_server(
        parse_args(
            [
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--root",
                str(tmp_path / "runs"),
                "--git-root",
                str(tmp_path / "git"),
                "--object-root",
                str(tmp_path / "objects"),
                "--loaded-world",
                str(world),
                "--control-token-file",
                str(token),
            ]
        )
    )
    assert not token.exists()
    assert not server.loaded_run.calls
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield server, fixture
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def api(loaded, path, *, token=None, body=None, headers=None):
    server, _ = loaded
    defaults = {"Content-Type": "application/json"}
    if token is not None:
        defaults["Authorization"] = "Bearer " + token
    req = Request(
        f"http://127.0.0.1:{server.server_port}" + path,
        json.dumps(body).encode() if body is not None else None,
        {**defaults, **(headers or {})},
    )
    try:
        response = urlopen(req, timeout=15)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.loads(response.read())


def session(loaded):
    code, data = api(loaded, "/_doubleagent/session", token="test-control")
    assert code == 200
    return data


def test_world_is_loaded_and_session_is_read_only_control_authenticated(loaded):
    data = session(loaded)
    assert data == session(loaded)
    assert data["services"] == {
        k: {"world_id": v["id"], "world_sha256": digest(v)} for k, v in loaded[1]["services"].items()
    }
    for token in (None, "wrong", data["run_token"]):
        assert api(loaded, "/_doubleagent/session", token=token)[0] == 401
    assert api(loaded, "/_doubleagent/seed", token="test-control", body=loaded[1])[0] == 409
    assert (
        api(loaded, "/_doubleagent/session", token="test-control", headers={"X-Doubleagent-Control-Token": "wrong"})[0]
        == 401
    )


def test_legacy_and_sdk_auth_do_not_rescue_invalid_headers(loaded):
    token = session(loaded)["run_token"]
    path = "/api/v3/user"
    assert api(loaded, path, token=token)[0] == 200
    basic = base64.b64encode(("eval:" + token).encode()).decode()
    assert api(loaded, path, headers={"Authorization": "Basic " + basic})[0] == 200
    for wrong in ("", "wrong", "test-control"):
        assert api(loaded, path, token=token, headers={"X-Doubleagent-Run-Token": wrong})[0] == 401
    assert api(loaded, path, token="test-control")[0] == 401


def test_islo_key_exchange_and_linear_legacy_authorization(loaded):
    token = session(loaded)["run_token"]
    code, data = api(loaded, "/auth/token", body={"access_key": token})
    assert code == 200
    assert api(loaded, "/factories", token=data["session_token"])[0] == 200
    assert api(loaded, "/auth/token", body={"access_key": "wrong"})[0] == 401
    for authorization in (token, "Bearer " + token):
        code, result = api(
            loaded,
            "/graphql",
            body={"query": "{viewer{id}}"},
            headers={"Authorization": authorization, "Host": "api.linear.app"},
        )
        assert code == 200 and result["data"]["viewer"]["id"]


def test_full_judge_call_effects_and_rejected_mutation_rollback(loaded):
    data = session(loaded)
    path = "/api/v3/repos/acme/widgets/issues/7/comments"
    assert api(loaded, path, token=data["run_token"], body={"body": "judge-visible"})[0] == 201
    _, calls = api(loaded, "/_doubleagent/calls?run_id=" + data["run_id"], token="test-control")
    row = calls["calls"][-1]
    assert {
        "seq",
        "ts",
        "tool",
        "argv",
        "kind",
        "world",
        "cwd",
        "ok",
        "exit_code",
        "status",
        "write",
        "route",
        "request",
        "effect",
    } <= row.keys()
    assert row["ok"] and row["write"] and row["kind"] == "write" and row["effect"]
    assert row["request"]["body"] == {"body": "judge-visible"}
    assert data["run_token"] not in json.dumps(calls) and "test-control" not in json.dumps(calls)
    assert (
        api(
            loaded,
            "/api/v3/repos/acme/widgets/issues/99999/comments",
            token=data["run_token"],
            body={"body": "rejected"},
        )[0]
        != 201
    )
    _, calls = api(loaded, "/_doubleagent/calls?run_id=" + data["run_id"], token="test-control")
    assert not calls["calls"][-1]["ok"] and "effect" not in calls["calls"][-1]


def test_reset_revokes_existing_session_and_never_reloads(loaded):
    data = session(loaded)
    assert api(loaded, "/_doubleagent/reset", token="test-control", body={"run_id": data["run_id"]})[0] == 200
    assert api(loaded, "/_doubleagent/session", token="test-control")[0] == 404
    assert api(loaded, "/api/v3/user", token=data["run_token"])[0] == 401
    assert api(loaded, "/_doubleagent/seed", token="test-control", body=loaded[1])[0] == 409


def test_control_file_permissions_symlinks_and_empty_content(tmp_path):
    path = tmp_path / "token"
    path.write_text("test-token")
    path.chmod(0o644)
    with pytest.raises(ValueError, match="0600"):
        read_control_token(path)
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        read_control_token(link)
    path.write_text("")
    with pytest.raises(ValueError, match="empty"):
        read_control_token(path)
