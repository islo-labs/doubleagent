import copy
import json
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from doubleagent.github.fixtures import build
from doubleagent.store import BadRequest, Gap


def request(url, path, token="", body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url + path, data=data, method=method, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=5) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def test_control_credential_is_separate_and_reset_revokes(store, http, world):
    assert request(http, "/_doubleagent/health")[0] == 401
    status, seeded = request(http, "/_doubleagent/seed", "control", {"world": world})
    assert status == 201
    token = seeded["run_token"]
    assert token != "control"
    assert request(http, "/_doubleagent/calls?run_id=" + seeded["run_id"], token)[0] == 401
    assert request(http, "/api/v3/user", "control")[0] == 401
    assert request(http, "/_doubleagent/reset", "control", {"run_id": seeded["run_id"]}) == (200, {"ok": True})
    assert request(http, "/api/v3/user", token)[0] == 401
    assert request(http, "/_doubleagent/reset", "control", {"run_id": seeded["run_id"]})[0] == 200


def test_sparse_requests_log_gap_and_run_continues(run, http):
    assert request(http, "/api/v3/repos/acme/widgets/issues/999", run.token)[0] == 404
    assert request(http, "/api/v3/repos/acme/widgets", run.token)[0] == 200
    gap = run.calls[0]
    assert gap["kind"] == "unsupported"
    assert gap["world"] == "widgets" and gap["request"]["path"].endswith("/999")
    assert gap["gap"] and not gap["ok"]
    assert run.calls[1]["ok"]
    assert run.token not in json.dumps(run.calls)


def test_blob_integrity_and_missing_are_gaps(run, tmp_path):
    log = run.repos["acme/widgets"]["jobs"][0]["log"]
    assert b"AssertionError" in run.blob(log)
    (tmp_path / "objects" / log["$blob"]).write_bytes(b"tampered")
    with pytest.raises(Gap, match="integrity"):
        run.blob(log)
    with pytest.raises(Gap):
        run.blob({"$blob": "../world.json"})
    with pytest.raises(Gap, match="not in the object store"):
        run.blob({"$blob": "0" * 64})


def test_two_runs_share_store_but_not_memory_or_git(store, world):
    a, b = store.seed(world), store.seed(world)
    assert a.token != b.token and a.git_path("acme/widgets") != b.git_path("acme/widgets")
    a.repo("acme/widgets")["issues"]["1"]["title"] = "only A"
    assert b.repo("acme/widgets")["issues"]["1"]["title"] == "Widget flickers"
    a.git("acme/widgets", "update-ref", "refs/heads/only-a", world["repos"]["acme/widgets"]["git"]["commits"][0])
    with pytest.raises(Gap):
        b.git("acme/widgets", "rev-parse", "--verify", "refs/heads/only-a")
    assert not (a.git_path("acme/widgets") / "objects/info/alternates").exists()


def test_fixture_deterministic_and_all_shas_exist(world, tmp_path, run):
    assert build(tmp_path / "fresh") == world  # a fresh build equals the copied template
    for repo in world["repos"].values():
        for ref, sha in repo["git"]["refs"].items():
            assert run.git("acme/widgets", "rev-parse", ref).decode().strip() == sha
        for number, pr in repo["pulls"].items():
            assert run.git("acme/widgets", "rev-parse", f"refs/pull/{number}/head").decode().strip() == pr["head"]["sha"]

        def check(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key in ("sha", "head_sha", "commit_id", "original_commit_id", "merge_commit_sha") and isinstance(child, str) and len(child) == 40:
                        run.git("acme/widgets", "cat-file", "-e", child)
                    check(child)
            elif isinstance(value, list):
                for child in value:
                    check(child)

        check(repo)


def test_seed_rejects_paths_and_inconsistent_pull_refs(store, world):
    bad = copy.deepcopy(world)
    bad["repos"]["acme/widgets"]["git"]["store"] = "../escape"
    with pytest.raises(BadRequest):
        store.seed(bad)
    bad = copy.deepcopy(world)
    bad["repos"]["acme/widgets"]["git"]["refs"]["refs/pull/999/head"] = bad["repos"]["acme/widgets"]["git"]["commits"][0]
    with pytest.raises(BadRequest, match="pull ref"):
        store.seed(bad)
    assert not store.runs


def test_failed_write_changes_nothing_and_other_run_isolated(store, world, http):
    a, b = store.seed(world), store.seed(world)
    before = copy.deepcopy(a.world)
    assert request(http, "/api/v3/repos/acme/widgets/issues/7/comments", a.token, {"body": ""})[0] == 422
    assert a.world == before
    assert not a.calls[-1]["ok"] and a.calls[-1]["write"]
    assert request(http, "/api/v3/repos/acme/widgets/issues/7/comments", a.token, {"body": "only A"})[0] == 201
    assert request(http, "/api/v3/repos/acme/widgets/issues/7/comments", a.token)[1][-1]["body"] == "only A"
    assert all(c["body"] != "only A" for c in request(http, "/api/v3/repos/acme/widgets/issues/7/comments", b.token)[1])
    assert world == before


def test_concurrent_runs_and_requests_have_serial_calls(store, world, http):
    a, b = store.seed(world), store.seed(world)

    def write(args):
        run, i = args
        return request(http, "/api/v3/repos/acme/widgets/issues/7/comments", run.token, {"body": f"{run.run_id}:{i}"})[0]

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(write, [(run, i) for i in range(4) for run in (a, b)]))
    assert statuses == [201] * 8
    for run in (a, b):
        assert [call["seq"] for call in run.calls] == [1, 2, 3, 4]
        comments = run.repo("acme/widgets")["comments"][-4:]
        assert len({c["id"] for c in comments}) == 4
        assert all(c["body"].startswith(run.run_id) for c in comments)


def test_failed_graphql_request_rolls_back_prior_mutation_refs(run, http):
    # Both fields validate against GitHub's schema. The second fails at runtime,
    # after the first would otherwise create a PR and its pull ref.
    run.git("acme/widgets", "update-ref", "refs/heads/atomic", run.repo("acme/widgets")["pulls"]["7"]["head"]["sha"])
    before = copy.deepcopy(run.world)
    refs_before = run.git("acme/widgets", "show-ref")
    query = """mutation {
      created:createPullRequest(input:{repositoryId:"R_10",baseRefName:"main",headRefName:"atomic",title:"Atomic"}) {pullRequest{id}}
      failed:addComment(input:{subjectId:"missing-node",body:"must fail"}) {commentEdge{node{id}}}
    }"""
    status, data = request(http, "/api/graphql", run.token, {"query": query})
    assert status == 200 and data.get("errors")
    assert run.world == before
    assert run.git("acme/widgets", "show-ref") == refs_before
    assert run.calls[-1]["write"] and not run.calls[-1]["ok"]


def test_different_worlds_share_one_immutable_repo_store(store, world):
    later = copy.deepcopy(world)
    later["id"] = "widgets-another-item"
    later["repos"]["acme/widgets"]["issues"] = {}
    before = {p.relative_to(store.git_root) for p in store.git_root.rglob("*")}
    a, b = store.seed(world), store.seed(later)
    assert a.world_id != b.world_id
    assert b.repo("acme/widgets")["issues"] == {}
    assert before == {p.relative_to(store.git_root) for p in store.git_root.rglob("*")}
    assert a.git("acme/widgets", "rev-parse", "HEAD") == b.git("acme/widgets", "rev-parse", "HEAD")


def test_graphql_selected_operation_determines_write_detection(run, http):
    query = """query Read{viewer{login}} mutation Write{addComment(input:{subjectId:"PR_107",body:"not selected"}){subject{id}}}"""
    before = copy.deepcopy(run.world)
    assert request(http, "/api/graphql", run.token, {"query": query, "operationName": "Read"})[0] == 200
    assert run.calls[-1]["kind"] == "read" and not run.calls[-1]["write"]
    assert run.world == before


def test_comment_writes_update_rest_counts_across_protocols(run, http):
    path = "/api/v3/repos/acme/widgets/pulls/7"
    initial = request(http, path, run.token)[1]["comments"]
    assert request(http, "/api/v3/repos/acme/widgets/issues/7/comments", run.token, {"body": "REST"})[0] == 201
    query = 'mutation{addComment(input:{subjectId:"PR_107",body:"GraphQL"}){subject{id}}}'
    assert not request(http, "/api/graphql", run.token, {"query": query})[1].get("errors")
    assert request(http, path, run.token)[1]["comments"] == initial + 2
