"""Baked serving uses the production SDK and preserves legacy eval protocols."""

import json
import os
import ssl
import subprocess
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from doubleagent.github.fixtures import build

from dispatcher.baked import BakedDispatcher, baked_server, control_token, identity


def api(url, path, token, body=None, headers=None):
    request = Request(
        url + path,
        json.dumps(body).encode() if body is not None else None,
        {"Authorization": "Bearer " + token, "Content-Type": "application/json", **(headers or {})},
    )
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.load(response)


@contextmanager
def boot(root, world):
    server = baked_server(
        ("127.0.0.1", 0),
        BakedDispatcher(root / "objects", root / "git"),
        world,
        "control",
        "https://private.example.test",
    )
    url = f"http://127.0.0.1:{server.server_port}"
    server.store.base_url = url
    server.baked_run.base_url = url
    for child in server.baked_run.services.values():
        child.base_url = url
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, url
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_baked_session_auth_hashes_isolation_effects_git_and_reset(tmp_path):
    github = build(tmp_path)
    linear = json.loads((Path(__file__).parents[2] / "linear/fixtures/example.json").read_text())
    world = {
        "services": {
            "github": github,
            "islo": {"id": "islo", "factories": [{"id": "00000000-0000-0000-0000-000000000001", "key": "acme"}]},
            "linear": linear,
        }
    }
    frozen = json.dumps(world, sort_keys=True)
    with boot(tmp_path, world) as (server, url), boot(tmp_path, world) as (_, other):
        assert api(url, "/_doubleagent/health", "control")[1]["ok"]
        session = api(url, "/_doubleagent/session", "control")[1]
        second = api(other, "/_doubleagent/session", "control")[1]
        token = session["run_token"]
        assert token != second["run_token"]
        assert session["services"] == {name: identity(fixture) for name, fixture in world["services"].items()}
        assert api(url, "/_doubleagent/session", token)[0] == 401
        assert api(url, "/_doubleagent/session", "wrong")[0] == 401
        assert api(url, "/_doubleagent/seed", "control", world)[0] == 409
        assert api(url, "/api/v3/repos/acme/widgets", token)[0] == 200
        path = "/api/v3/repos/acme/widgets/issues/7/comments"
        before = api(other, path, second["run_token"])[1]
        assert api(url, path, token, {"body": "baked write"})[0] == 201
        assert api(other, path, second["run_token"])[1] == before
        calls = api(url, "/_doubleagent/calls?run_id=" + session["run_id"], "control")[1]["calls"]
        assert calls[-1]["write"] and calls[-1]["effect"] and calls[-1]["request"]["body"] == {"body": "baked write"}
        assert api(url, "/api/v3/repos/acme/widgets", token, headers={"X-Doubleagent-Run-Token": "wrong"})[0] == 401
        assert api(url, "/api/v3/repos/acme/widgets", token, headers={"X-Original-Host": "unknown.test"})[0] == 404
        status, exchange = api(url, "/auth/token", "", {"access_key": token})
        assert status == 200 and exchange["session_token"]
        assert api(url, "/factories", exchange["session_token"])[0] == 200
        assert api(url, "/graphql", token, {"query": "{ viewer { id } }"}, {"Host": "api.linear.app"})[0] == 200
        done = subprocess.run(
            [
                "git",
                "-c",
                "credential.helper=",
                "-c",
                f"http.extraHeader=Authorization: Bearer {token}",
                "ls-remote",
                url + "/acme/widgets.git",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert done.returncode == 0, done.stderr
        assert "refs/heads/main" in done.stdout
        assert api(url, "/_doubleagent/reset", "control", {"run_id": session["run_id"]})[0] == 200
        assert api(url, "/api/v3/repos/acme/widgets", token)[0] == 401
        assert api(url, "/_doubleagent/session", "control")[0] == 404
        assert not server.store.runs
    assert json.dumps(world, sort_keys=True) == frozen


def test_token_file_is_private_consumed_and_rejects_bad_inputs(tmp_path):
    path = tmp_path / "control"
    path.write_text("secret")
    with pytest.raises(ValueError, match="0600"):
        control_token(path)
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        control_token(link)
    assert control_token(path) == "secret" and not path.exists()
    path.touch(mode=0o600)
    with pytest.raises(ValueError, match="empty"):
        control_token(path)


def test_real_pinned_gh_reads_and_writes_baked_world(tmp_path):
    binary = os.environ.get("DA_GH")
    if not binary:
        pytest.skip("DA_GH selects pinned client")
    assert subprocess.check_output([binary, "--version"], text=True).startswith("gh version 2.102.0 ")
    world = {"services": {"github": build(tmp_path)}}
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
        ],
        check=True,
        capture_output=True,
    )
    with boot(tmp_path, world) as (server, _):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        url = f"https://localhost:{server.server_port}"
        server.baked_run.services["github"].base_url = url
        token = server.baked_run.token
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "GH_HOST": url.removeprefix("https://"),
            "GH_TOKEN": token,
            "GH_ENTERPRISE_TOKEN": token,
            "SSL_CERT_FILE": str(cert),
            "GH_PROMPT_DISABLED": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
        }
        for args in (
            ["pr", "view", "7", "--repo", "acme/widgets", "--json", "number,title"],
            ["pr", "comment", "7", "--repo", "acme/widgets", "--body", "baked gh write"],
        ):
            done = subprocess.run([binary, *args], env=env, capture_output=True, text=True, timeout=30)
            assert done.returncode == 0, done.stderr
        calls = server.baked_run.eval_calls
        assert any(row["write"] and row.get("effect") for row in calls)
        assert not any(row["kind"] == "unsupported" for row in calls)
