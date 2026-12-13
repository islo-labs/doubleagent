"""Exercise the shipped SDK HTTP front, not the evals compatibility harness."""

import base64
import copy
import http.client
import json
import os
import ssl
import subprocess
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import pytest
from doubleagent.github.fixtures import build
from doubleagent_sdk import Server
from doubleagent_sdk.testing import Client

from dispatcher.service import Dispatcher


@pytest.fixture
def deployed(tmp_path):
    world = build(tmp_path)
    linear = json.loads((Path(__file__).parents[2] / "linear/fixtures/example.json").read_text())
    fixture = {"services": {"github": world, "islo": {"id": "acme-islo"}, "linear": linear}}
    server = Server(
        ("127.0.0.1", 0),
        Dispatcher(tmp_path / "objects", tmp_path / "git"),
        control_token="control",
        run_token_header="X-Eval-Run",
        base_url="https://private.share.test",
        hosted=True,
    )
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    client = Client(f"http://127.0.0.1:{server.server_port}", control_token="control", run_token_header="X-Eval-Run")
    seeded = client.seed(fixture)
    yield server, client, seeded, fixture
    server.shutdown()
    thread.join()
    server.server_close()


def api(deployed, path, host="api.github.com", method="GET", body=None, token=True):
    _, client, seeded, _ = deployed
    return client.request(
        method,
        path,
        body,
        token=seeded["run_token"] if token is True else token,
        headers={} if host is None else {"X-Original-Host": host},
    )


def raw(deployed, path, host="raw.githubusercontent.com", method="GET", token=True):
    _, client, seeded, _ = deployed
    target = urlsplit(path)
    headers = {"X-Original-Host": host}
    if token:
        headers["X-Eval-Run"] = seeded["run_token"] if token is True else token
    request = Request(
        client.base_url + target.path + ("?" + target.query if target.query else ""), headers=headers, method=method
    )
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.read(), response.headers


@pytest.mark.parametrize("host", ["api.github.com", "github.fake.islo.dev", "API.GITHUB.COM:443"])
def test_github_shared_path_and_canonical_urls(deployed, host):
    reply = api(deployed, "/graphql", host, "POST", {"query": "{viewer{login}}"})
    assert reply.status == 200 and reply.data["data"]["viewer"]["login"] == "eval-bot"
    repo = api(deployed, "/repos/acme/widgets", host).data
    assert repo["url"] == "https://api.github.com/repos/acme/widgets"
    assert repo["html_url"] == "https://github.com/acme/widgets"


@pytest.mark.parametrize("host", ["api.linear.app", "linear.fake.islo.dev"])
def test_linear_shared_graphql_path(deployed, host):
    reply = api(deployed, "/graphql", host, "POST", {"query": "{viewer{id name}}"})
    assert reply.status == 200 and reply.data["data"]["viewer"]["name"]


@pytest.mark.parametrize("host", ["api.islo.dev", "islo.fake.islo.dev"])
def test_islo_with_gateway_header_and_no_vendor_credential(deployed, host):
    reply = api(deployed, "/auth/token", host, "POST", {"access_key": "synthetic-placeholder"})
    assert reply.status == 200 and reply.data["session_token"]
    assert api(deployed, "/factories", host).data == []


@pytest.mark.parametrize("host", ["api.islo.dev", "islo.fake.islo.dev"])
def test_routed_islo_region_discovery_keeps_compute_requests_on_claimed_host(deployed, host):
    server, client, _, fixture = deployed
    fixture["services"]["islo"]["sandboxes"] = [{"name": "region-sandbox"}]
    seeded = client.seed(fixture)
    discovery = client.request("GET", "/tenants/regions", token=seeded["run_token"], headers={"X-Original-Host": host})
    assert discovery.status == 200
    region = discovery.data["regions"][0]
    assert region["api_url"] == "https://api.islo.dev"
    assert region["ws_url"] == "wss://api.islo.dev"

    # Stand in for the gateway: connect only to the local production SDK
    # server, selecting the inspected host from the origin discovery returned.
    compute = urlsplit(region["api_url"])
    path = compute.path + "/sandboxes"
    followup = client.request("GET", path, token=seeded["run_token"], headers={"X-Original-Host": compute.netloc})
    assert followup.status == 200
    assert [item["name"] for item in followup.data["items"]] == ["region-sandbox"]
    assert server.store.authenticate(seeded["run_token"]).calls[-1]["tool"] == "islo"
    for token in (None, "wrong", "control"):
        assert (
            client.request(
                "GET",
                path,
                token=token,
                headers={"X-Original-Host": compute.netloc, "Authorization": "Bearer " + seeded["run_token"]},
            ).status
            == 401
        )


def test_local_islo_region_discovery_retains_explicit_base_url(deployed):
    _, client, seeded, _ = deployed
    local = client.request(
        "GET",
        "/tenants/regions",
        token=seeded["run_token"],
        headers={"Authorization": "Bearer " + seeded["run_token"]},
    )
    assert local.status == 200
    region = local.data["regions"][0]
    assert region["api_url"] == "https://private.share.test"
    assert region["ws_url"] == "wss://private.share.test"
    # Local adaptation must not mutate the canonical region fixture.
    routed = api(deployed, "/tenants/regions", "api.islo.dev")
    assert routed.status == 200
    assert routed.data["regions"][0]["api_url"] == "https://api.islo.dev"
    assert routed.data["regions"][0]["ws_url"] == "wss://api.islo.dev"


@pytest.mark.parametrize("token", [None, "wrong", "control"])
def test_original_host_never_authenticates_or_rescues_a_run(deployed, token):
    assert api(deployed, "/graphql", "api.linear.app", "POST", {"query": "{viewer{id}}"}, token).status == 401
    assert raw(deployed, "/acme/widgets/main/README.md", token=token)[0] == 401


@pytest.mark.parametrize(
    "host",
    [
        "unknown.example",
        "raw.githubusercontent.com.evil.test",
        "other.githubusercontent.com",
        "https://api.github.com",
        "api.github.com@evil.test",
        "api.github.com/path",
        "",
    ],
)
def test_unclaimed_original_host_refused_and_logged_even_with_known_prefix(deployed, host):
    assert api(deployed, "/api/v3/user", host).status == 404
    server, client, seeded, _ = deployed
    events = client.request("GET", "/_doubleagent/events?run_id=" + seeded["run_id"], control=True).data["events"]
    assert events[-1]["tool"] == "dispatcher" and events[-1]["kind"] == "unsupported"
    assert seeded["run_token"] not in json.dumps(events)
    assert "control" not in json.dumps(events)
    assert (
        client.request("GET", "/_doubleagent/events?run_id=" + seeded["run_id"], token=seeded["run_token"]).status
        == 401
    )
    assert server.store.authenticate(seeded["run_token"]) is not None


def test_duplicate_host_or_run_token_is_not_trusted(deployed):
    server, _, seeded, _ = deployed
    for name in ("X-Original-Host", "X-Eval-Run"):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.putrequest("GET", "/api/v3/user")
        conn.putheader("X-Eval-Run", seeded["run_token"])
        conn.putheader("X-Original-Host", "api.github.com")
        conn.putheader(name, "api.linear.app" if name == "X-Original-Host" else seeded["run_token"])
        conn.endheaders()
        reply = conn.getresponse()
        assert reply.status == (404 if name == "X-Original-Host" else 401)
        reply.read()
        conn.close()


def test_phase_one_prefixes_and_issued_session_still_dispatch(deployed):
    server, client, seeded, _ = deployed
    assert api(deployed, "/api/v3/user", None).data["login"] == "eval-bot"
    assert api(deployed, "/api/graphql", None, "POST", {"query": "{viewer{login}}"}).status == 200
    assert api(deployed, "/graphql", None, "POST", {"query": "{viewer{name}}"}).status == 200
    jwt = api(deployed, "/auth/token", None, "POST", {"access_key": seeded["run_token"]}).data["session_token"]
    assert (
        client.request(
            "GET", "/factories", token=seeded["run_token"], headers={"Authorization": "Bearer " + jwt}
        ).status
        == 200
    )
    # Issued credentials cannot rescue an unknown original host or invalid run header.
    assert client.request("GET", "/factories", token="wrong", headers={"Authorization": "Bearer " + jwt}).status == 401
    assert api(deployed, "/unknown", None).status == 404
    assert api(deployed, "/api/v3/user", "unknown.test").status == 404
    # Direct claimed Host supports canonical surfaces too.
    assert client.request("GET", "/user", token=seeded["run_token"], headers={"Host": "api.github.com"}).status == 200
    assert server.store.authenticate(seeded["run_token"])


def test_follow_download_url_and_head_match_phase_one(deployed):
    content = api(deployed, "/repos/acme/widgets/contents/README.md").data
    assert urlsplit(content["download_url"]).netloc == "raw.githubusercontent.com"
    status, data, headers = raw(deployed, content["download_url"])
    assert status == 200 and data == base64.b64decode(content["content"]) == b"# Widgets\n"
    assert headers["Content-Type"] == "application/octet-stream"
    status, body, headers = raw(deployed, content["download_url"], method="HEAD")
    assert status == 200 and body == b"" and int(headers["Content-Length"]) == len(data)
    local = api(deployed, "/api/v3/repos/acme/widgets/contents/README.md", None).data
    assert local["download_url"].startswith("https://private.share.test/api/v3/")
    assert raw(deployed, local["download_url"], host="api.github.com")[:2] == (200, data)


def test_download_binary_written_in_same_run_and_encoded_ref(deployed):
    server, _, seeded, _ = deployed
    payload = b"\x00\xffsynthetic bytes\n"
    reply = api(
        deployed,
        "/repos/acme/widgets/contents/docs/hello%20world.bin",
        method="PUT",
        body={"message": "Synthetic binary", "content": base64.b64encode(payload).decode()},
    )
    assert reply.status == 201
    assert raw(deployed, reply.data["content"]["download_url"])[:2] == (200, payload)
    state = server.store.authenticate(seeded["run_token"]).services["github"].github
    state.git("acme/widgets", "update-ref", "refs/heads/docs/raw", "refs/heads/main")
    assert raw(deployed, "/acme/widgets/docs%2Fraw/README.md")[:2] == (200, b"# Widgets\n")


@pytest.mark.parametrize(
    "path,method",
    [
        ("/acme/widgets/main/missing", "GET"),
        ("/acme/widgets/main/", "GET"),
        ("/acme/widgets/main/README.md", "PUT"),
        ("/acme/widgets/main", "GET"),
    ],
)
def test_raw_gaps(deployed, path, method):
    assert raw(deployed, path, method=method)[0] == 404
    server, _, seeded, _ = deployed
    assert server.store.authenticate(seeded["run_token"]).calls[-1]["kind"] == "unsupported"


def test_pagination_new_objects_and_graphql_fallback_urls(deployed):
    page = api(deployed, "/repos/acme/widgets/issues?per_page=1")
    assert page.headers["Link"].startswith("<https://api.github.com/repos/acme/widgets/issues?")
    created = api(deployed, "/repos/acme/widgets/issues", method="POST", body={"title": "Routed issue"}).data
    assert created["url"].startswith("https://api.github.com/repos/")
    assert created["html_url"].startswith("https://github.com/")
    release = api(deployed, "/repos/acme/widgets/releases", method="POST", body={"tag_name": "routed-v1"}).data
    assert release["upload_url"].startswith("https://uploads.github.com/")
    server, _, seeded, _ = deployed
    state = server.store.authenticate(seeded["run_token"]).services["github"].github
    state.repos["acme/widgets"]["repository"].pop("html_url", None)
    repo = api(
        deployed, "/graphql", method="POST", body={"query": '{repository(owner:"acme",name:"widgets"){url}}'}
    ).data
    assert repo["data"]["repository"]["url"] == "https://github.com/acme/widgets"


def test_isolation_rollback_reset_and_atomic_invalid_seed(deployed):
    server, client, seeded, fixture = deployed
    other = client.seed(fixture)
    run = server.store.authenticate(seeded["run_token"])
    state = run.services["github"].github
    before, refs = copy.deepcopy(state.world), state.git("acme/widgets", "show-ref")
    query = 'mutation {a:addComment(input:{subjectId:"PR_107",body:"rollback"}){subject{id}} b:addComment(input:{subjectId:"missing",body:"fail"}){subject{id}}}'
    assert api(deployed, "/graphql", method="POST", body={"query": query}).data.get("errors")
    assert state.world == before and state.git("acme/widgets", "show-ref") == refs
    api(deployed, "/repos/acme/widgets/issues", method="POST", body={"title": "only A"})
    assert server.store.authenticate(other["run_token"]).services["github"].github.world == before
    invalid = copy.deepcopy(fixture)
    invalid["services"]["islo"] = {}
    count = len(server.store.runs)
    assert client.request("POST", "/_doubleagent/seed", invalid, control=True).status == 422
    assert len(server.store.runs) == count
    assert client.request("GET", "/_doubleagent/health", token=seeded["run_token"]).status == 401
    directory = run.directory
    assert client.reset(seeded["run_id"]).status == 200 and not directory.exists()
    assert api(deployed, "/user").status == 401
    assert (
        client.request("GET", "/user", token=other["run_token"], headers={"X-Original-Host": "api.github.com"}).status
        == 200
    )


def test_sparse_seeded_binary_and_unseeded_service(deployed):
    _, client, _, _ = deployed
    fixture = {
        "services": {
            "github": {
                "version": 1,
                "id": "sparse",
                "repos": {
                    "acme/widgets": {
                        "repository": {"default_branch": "main"},
                        "contents": {"file.bin": {"encoding": "base64", "content": "AP8="}},
                    }
                },
            }
        }
    }
    seeded = client.seed(fixture)
    assert raw(deployed, "/acme/widgets/main/file.bin", token=seeded["run_token"])[:2] == (200, b"\x00\xff")
    assert api(deployed, "/factories", "api.islo.dev", token=seeded["run_token"]).status == 404


def test_real_curl_follows_authenticated_download_over_verified_tls(deployed, tmp_path):
    server, _, seeded, _ = deployed
    # Upgrade this local SDK listener to TLS; no external host is dialed.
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
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)

    def curl(path, host):
        return subprocess.check_output(
            [
                "curl",
                "--fail",
                "--silent",
                "--show-error",
                "--noproxy",
                "*",
                "--cacert",
                str(cert),
                "-H",
                "X-Original-Host: " + host,
                "-H",
                "X-Eval-Run: " + seeded["run_token"],
                f"https://localhost:{server.server_port}" + path,
            ],
            timeout=10,
        )

    metadata = json.loads(curl("/repos/acme/widgets/contents/README.md", "api.github.com"))
    target = urlsplit(metadata["download_url"])
    assert target.hostname == "raw.githubusercontent.com"
    assert curl(target.path, target.hostname) == b"# Widgets\n"
    binary = os.environ.get("DA_GH")
    if binary:
        output = subprocess.check_output(
            [
                binary,
                "api",
                f"https://localhost:{server.server_port}/repos/acme/widgets/issues?per_page=1",
                "--include",
                "-H",
                "X-Original-Host: api.github.com",
                "-H",
                "X-Eval-Run: " + seeded["run_token"],
            ],
            env={
                **os.environ,
                "GH_TOKEN": "synthetic",
                "GH_ENTERPRISE_TOKEN": "synthetic",
                "GH_HOST": f"localhost:{server.server_port}",
                "SSL_CERT_FILE": str(cert),
                "GH_CONFIG_DIR": str(tmp_path / "gh-config"),
                "GH_PROMPT_DISABLED": "1",
            },
            timeout=15,
        )
        assert b"https://api.github.com/repos/acme/widgets/issues?" in output
    subprocess.run(
        [
            "git",
            "-c",
            "http.sslCAInfo=" + str(cert),
            "-c",
            "http.extraHeader=X-Eval-Run: " + seeded["run_token"],
            "-c",
            "http.extraHeader=X-Original-Host: github.com",
            "clone",
            f"https://localhost:{server.server_port}/acme/widgets.git",
            str(tmp_path / "cloned"),
        ],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        check=True,
        capture_output=True,
        timeout=15,
    )
    assert (tmp_path / "cloned/README.md").read_bytes() == b"# Widgets\n"


def test_local_created_urls_are_canonical_when_read_through_route(deployed):
    issue = api(deployed, "/api/v3/repos/acme/widgets/issues", None, "POST", {"title": "Local write"}).data
    assert issue["url"].startswith("https://private.share.test/api/v3/")
    read = api(deployed, f"/repos/acme/widgets/issues/{issue['number']}").data
    assert read["url"].startswith("https://api.github.com/")
    assert read["html_url"].startswith("https://github.com/")


@pytest.mark.parametrize("path", ["/job-runs", "/compute-events", "/integrations", "/tenants", "/sandboxes"])
def test_historical_islo_prefixes_still_claim_requests(deployed, path):
    server, client, seeded, _ = deployed
    reply = client.request(
        "GET", path, token=seeded["run_token"], headers={"Authorization": "Bearer " + seeded["run_token"]}
    )
    assert reply.status != 500
    events = server.store.authenticate(seeded["run_token"]).calls
    assert events[-1]["tool"] == "islo"
