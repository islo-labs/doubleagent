"""Canonical deployed HTTP front, without the moved tests' gateway adapter."""

import copy
from contextlib import contextmanager
from threading import Thread

import pytest
from doubleagent_sdk import Server
from doubleagent_sdk.server import CONTROL_HEADER
from doubleagent_sdk.testing import Client

from doubleagent.github.service import GitHub


@contextmanager
def deployed(tmp_path, *, base_url="https://github.example.test"):
    server = Server(
        ("127.0.0.1", 0),
        GitHub(tmp_path / "objects", tmp_path / "git"),
        control_token="control",
        run_token_header="X-Eval-Run",
        base_url=base_url,
    )
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield server, Client(f"http://127.0.0.1:{server.server_port}", control_token="control", run_token_header="X-Eval-Run")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_canonical_isolation_auth_reset_and_urls(tmp_path, world):
    before = copy.deepcopy(world)
    with deployed(tmp_path) as (server, client):
        a, b = client.seed(world), client.seed(world)
        path = "/repos/acme/widgets/issues/7/comments"
        read = lambda run: client.request("GET", path, token=run["run_token"])
        original = read(b).data
        assert client.request("POST", path, {"body": "only A"}, token=a["run_token"]).status == 201
        assert read(a).data[-1]["body"] == "only A"
        assert read(b).data == original
        for token in (None, "wrong", "control"):
            assert client.request("GET", path, token=token).status == 401
        # Vendor credentials cannot rescue a missing or invalid gateway header.
        for token in (None, "wrong"):
            assert client.request("GET", path, token=token, headers={"Authorization": "Bearer " + a["run_token"]}).status == 401
        assert client.request("GET", path, token=b["run_token"], headers={"Authorization": "Bearer " + a["run_token"]}).data == original
        for control in ("wrong", a["run_token"]):
            assert client.request("POST", "/_doubleagent/reset", {"run_id": a["run_id"]}, headers={CONTROL_HEADER: control}).status == 401
        repo = client.request("GET", "/repos/acme/widgets", token=a["run_token"]).data
        assert repo["clone_url"] == "https://github.example.test/acme/widgets.git"
        assert repo["html_url"] == "https://github.example.test/acme/widgets"
        assert client.request("POST", "/_doubleagent/reset", {}, control=True).status == 400
        directory = server.store.runs[a["run_id"]].directory
        assert client.reset(a["run_id"]).status == 200
        assert not directory.exists()
        assert read(a).status == 401
        assert read(b).data == original
        assert client.reset(a["run_id"]).status == 200
    assert world == before


@pytest.mark.parametrize("suffix", ["/user", "/repos/acme/widgets", "/repos/acme/widgets/issues", "/nothing"])
def test_rest_aliases_and_original_host(tmp_path, world, suffix):
    with deployed(tmp_path) as (_, client):
        token = client.seed(world)["run_token"]
        get = lambda path, host="api.github.com": client.request("GET", path, token=token, headers={"X-Original-Host": host})
        plain, prefixed = get(suffix), get("/api/v3" + suffix)
        assert (plain.status, plain.data) == (prefixed.status, prefixed.data)
        assert get(suffix, "github.com").status == 404
        assert get(suffix, "unknown.example.test").status == 404
        assert get("/api/v3/api/v3" + suffix).status == 404


def test_graphql_alias_mutations_and_failure_rollback(tmp_path, world):
    with deployed(tmp_path) as (server, client):
        token = client.seed(world)["run_token"]
        post = lambda path, query: client.request("POST", path, {"query": query}, token=token, headers={"X-Original-Host": "api.github.com"})
        replies = [post(path, "{viewer{login}}") for path in ("/graphql", "/api/graphql", "/api/v3/graphql")]
        assert all(r.status == 200 and r.data == replies[0].data for r in replies)
        state = server.store.authenticate(token).github
        before, refs = copy.deepcopy(state.world), state.git("acme/widgets", "show-ref")
        query = """mutation {
          changed:addComment(input:{subjectId:"PR_107",body:"must roll back"}){subject{id}}
          failed:addComment(input:{subjectId:"missing",body:"fail"}){subject{id}}
        }"""
        assert post("/graphql", query).data.get("errors")
        assert state.world == before and state.git("acme/widgets", "show-ref") == refs
        assert post("/api/v3/graphql", 'mutation{addComment(input:{subjectId:"PR_107",body:"alias write"}){subject{id}}}').data.get("data")
        assert state.world != before


def test_canonical_git_host_surface(tmp_path, world):
    from urllib.request import Request, urlopen

    with deployed(tmp_path) as (server, client):
        token = client.seed(world)["run_token"]
        path = "/acme/widgets.git/info/refs?service=git-upload-pack"
        assert client.request("GET", path, token=token, headers={"X-Original-Host": "api.github.com"}).status == 404
        request = Request(f"http://127.0.0.1:{server.server_port}" + path, headers={"X-Eval-Run": token, "X-Original-Host": "github.com"})
        with urlopen(request, timeout=10) as reply:
            assert reply.status == 200
            assert b"git-upload-pack" in reply.read()
        # The deployed front deliberately has no eval call-log endpoint.
        assert client.request("GET", "/_doubleagent/calls", control=True).status == 404


def test_storage_cli_help_and_hosted_configuration():
    import os
    import subprocess
    import sys

    help_text = subprocess.check_output([sys.executable, "server/main.py", "--help"], text=True)
    assert all(flag in help_text for flag in ("--git-root", "--object-root", "--base-url", "--run-token-header"))
    env = {k: v for k, v in os.environ.items() if k != "DA_CONTROL_TOKEN"}
    result = subprocess.run([sys.executable, "server/main.py", "--hosted", "--base-url", "https://github.example.test"], env=env, capture_output=True, text=True)
    assert result.returncode != 0 and "DA_CONTROL_TOKEN" in result.stderr


def test_api_repository_names_ending_in_dot_git_are_rest(tmp_path, world):
    sparse = copy.deepcopy(world)
    repo = sparse["repos"].pop("acme/widgets")
    repo.pop("git")
    sparse["repos"]["acme/widgets.git"] = repo
    with deployed(tmp_path) as (_, client):
        token = client.seed(sparse)["run_token"]
        for path in ("/repos/acme/widgets.git/issues", "/api/v3/repos/acme/widgets.git/issues"):
            reply = client.request("GET", path, token=token, headers={"X-Original-Host": "api.github.com"})
            assert reply.status == 200 and isinstance(reply.data, list)
