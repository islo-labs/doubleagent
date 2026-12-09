"""Standalone protocol boundaries, also exercised against the CLI-started service."""

import os

from linear.fixtures import ISSUE, build
from tests.helpers import raw, seed
from tests.test_linear import gql, make_issue


def test_gateway_host_run_isolation_and_reset(http):
    url = os.environ.get("DOUBLEAGENT_LINEAR_URL", http)
    runs = [seed(url, build()) for _ in range(2)]
    a, b = [run["run_token"] for run in runs]
    try:
        body = {"query": '{issue(id:"ACME-1"){ id title }}'}
        assert raw(url, "/graphql", a, body, headers={"Host": "127.0.0.1", "X-Original-Host": "api.linear.app"})[:2] == (200, {"data": {"issue": {"id": ISSUE, "title": "Fix widgets"}}})
        created = make_issue(url, a)[1]["data"]["issueCreate"]["issue"]
        assert gql(url, a, "query($id:String!){ issue(id:$id){ id }}", {"id": created["id"]})[1]["data"]["issue"]["id"] == created["id"]
        assert gql(url, b, "query($id:String!){ issue(id:$id){ id }}", {"id": created["id"]})[1]["errors"]
        # Authorization is vendor context and cannot select or rescue a run.
        for token in ("", "wrong", "control"):
            assert raw(url, "/graphql", token, body, headers={"Authorization": "Bearer " + a})[0] == 401
        assert raw(url, "/graphql", a, body, headers={"Authorization": "Bearer unrelated-vendor-key"})[0] == 200
        assert raw(url, "/_doubleagent/reset", "control", {"run_id": runs[0]["run_id"]})[0] == 200
        assert raw(url, "/graphql", a, body)[0] == 401
        assert raw(url, "/graphql", b, body)[0] == 200
        assert make_issue(url, b)[1]["data"]["issueCreate"]["issue"] == created
    finally:
        for run in runs:
            raw(url, "/_doubleagent/reset", "control", {"run_id": run["run_id"]})


def test_control_credentials_and_rejected_seed_leave_runs_intact(http, store):
    seeded = seed(http, build())
    token = seeded["run_token"]
    for credential in ("", "wrong", token):
        assert raw(http, "/_doubleagent/health", credential)[0] == 401
        assert raw(http, "/_doubleagent/reset", credential, {"run_id": seeded["run_id"]})[0] == 401
        assert raw(http, "/_doubleagent/seed", credential, build())[0] == 401
    assert raw(http, "/_doubleagent/seed", "control", {"services": {"linear": build()}})[0] == 422
    assert list(store.runs) == [seeded["run_id"]]
    assert gql(http, token, '{issue(id:"ACME-1"){ id }}')[0] == 200
    assert raw(http, "/_doubleagent/reset", "control", {})[0] == 400
    assert raw(http, "/_doubleagent/reset", "control", {"run_id": seeded["run_id"]})[0] == 200
    assert raw(http, "/_doubleagent/reset", "control", {"run_id": seeded["run_id"]})[0] == 200
