"""Observable REST behavior, using the same world as the TLS command proof."""

import base64
import copy

import pytest

from doubleagent.github import rest
from doubleagent.store import BadRequest, Gap


def call(run, path, method="GET", body=None, query=None, headers=None):
    return rest.serve(run, method, f"/repos/acme/widgets{path}", query or {}, body or {}, headers or {})


def test_repo_pull_issue_reads_and_pagination(run):
    assert call(run, "").data["full_name"] == "acme/widgets"
    assert call(run, "/pulls/7").data["state"] == "open"
    assert call(run, "/pulls/8").data["merged"] is True
    assert call(run, "/issues/1").data["number"] == 1
    assert [p["number"] for p in call(run, "/pulls").data] == [7]
    assert len(call(run, "/pulls", query={"state": ["all"]}).data) == 2
    page = call(run, "/pulls", query={"state": ["all"], "per_page": ["1"]})
    assert len(page.data) == 1
    assert 'rel="next"' in page.headers["Link"]
    assert "state=all" in page.headers["Link"]
    assert call(run, "/pulls", query={"state": ["all"], "per_page": ["1"], "page": ["2"]}).data[0]["number"] == 7  # newest first: page 1 was #8


def test_issue_comment_create_read_edit_delete_and_isolation(run, store, world):
    other = store.seed(world)
    created = call(run, "/issues/7/comments", "POST", {"body": "A local comment"})
    assert created.status == 201
    ident = created.data["id"]
    assert created.data["body"] == "A local comment"
    assert any(c["id"] == ident for c in call(run, "/issues/7/comments").data)
    assert all(c["id"] != ident for c in call(other, "/issues/7/comments").data)
    assert call(run, f"/issues/comments/{ident}", "PATCH", {"body": "Edited"}).data["body"] == "Edited"
    assert call(run, f"/issues/comments/{ident}", "DELETE").status == 204
    with pytest.raises(Gap):
        call(run, f"/issues/comments/{ident}")


def test_missing_objects_are_gaps_and_failed_writes_do_not_change_world(run):
    before = copy.deepcopy(run.world)
    for path in ("/pulls/999", "/issues/999", "/actions/jobs/999/logs", "/contents/not-present", "/unimplemented"):
        with pytest.raises(Gap):
            call(run, path)
    with pytest.raises(BadRequest):
        call(run, "/issues/7/comments", "POST", {})
    with pytest.raises(BadRequest):
        call(run, "/pulls/7", "PATCH", {"state": "invented"})
    with pytest.raises(BadRequest):
        call(run, "/pulls/7/merge", "PUT", {"sha": "wrong"})
    assert run.world == before


def test_review_reply_and_review_are_visible_on_later_reads(run):
    parent = call(run, "/pulls/7/comments").data[0]
    reply = call(run, f"/pulls/7/comments/{parent['id']}/replies", "POST", {"body": "Please see the update"})
    assert reply.status == 201
    assert reply.data["in_reply_to_id"] == parent["id"]
    assert reply.data["path"] == parent["path"]
    assert any(c["body"] == "Please see the update" for c in call(run, "/pulls/7/comments").data)
    review = call(run, "/pulls/7/reviews", "POST", {"event": "APPROVE", "body": "Reviewed"})
    assert review.data["state"] == "APPROVED"
    assert any(r["id"] == review.data["id"] for r in call(run, "/pulls/7/reviews").data)
    before = copy.deepcopy(run.world)
    with pytest.raises(BadRequest):
        call(run, "/pulls/7/reviews", "POST", {"event": "REQUEST_CHANGES"})
    assert run.world == before


def test_pull_close_reopen_and_merge(run):
    assert call(run, "/pulls/7", "PATCH", {"state": "closed"}).data["state"] == "closed"
    assert call(run, "/pulls/7", "PATCH", {"state": "open"}).data["state"] == "open"
    assert call(run, "/pulls/7/merge").status == 404
    merged = call(run, "/pulls/7/merge", "PUT", {"sha": call(run, "/pulls/7").data["head"]["sha"]})
    assert merged.data["merged"] is True
    assert call(run, "/pulls/7/merge").status == 204
    assert call(run, "/pulls/7").data["state"] == "closed"
    assert run.git("acme/widgets", "rev-parse", "refs/heads/main").decode().strip() == merged.data["sha"]
    with pytest.raises(BadRequest):
        call(run, "/pulls/7", "PATCH", {"state": "open"})


def test_pull_create_from_real_run_refs(run):
    source = call(run, "/pulls/7").data
    call(run, "/pulls/7", "PATCH", {"state": "closed"})
    result = call(run, "/pulls", "POST", {"title": "A new proposal", "body": "details", "head": source["head"]["ref"], "base": source["base"]["ref"]})
    assert result.status == 201
    assert result.data["number"] == 9
    assert call(run, "/pulls/9").data["title"] == "A new proposal"
    assert run.git("acme/widgets", "rev-parse", "refs/pull/9/head").decode().strip() == result.data["head"]["sha"]
    before = copy.deepcopy(run.world)
    with pytest.raises(BadRequest):
        call(run, "/pulls", "POST", {"title": "Duplicate", "head": source["head"]["ref"], "base": source["base"]["ref"]})
    assert run.world == before


def test_actions_jobs_artifacts_and_hash_backed_logs(run):
    workflows = call(run, "/actions/runs").data
    assert workflows["total_count"] >= 1
    workflow = workflows["workflow_runs"][0]
    assert call(run, f"/actions/runs/{workflow['id']}").data["conclusion"] == "failure"
    jobs = call(run, f"/actions/runs/{workflow['id']}/jobs").data["jobs"]
    assert jobs
    log = call(run, f"/actions/jobs/{jobs[0]['id']}/logs")
    assert log.status == 200 and isinstance(log.data, bytes) and log.data
    assert "log" not in jobs[0]
    artifacts = call(run, f"/actions/runs/{workflow['id']}/artifacts").data["artifacts"]
    assert artifacts
    archive = call(run, f"/actions/artifacts/{artifacts[0]['id']}/zip")
    assert archive.status == 200 and isinstance(archive.data, bytes) and archive.data
    assert "archive" not in artifacts[0]


def test_git_backed_contents_trees_commits_compare_and_diff(run):
    pull = call(run, "/pulls/7").data
    base, head = pull["base"]["sha"], pull["head"]["sha"]
    content = call(run, "/contents/README.md", query={"ref": [head]}).data
    assert content["encoding"] == "base64"
    assert base64.b64decode(content["content"])
    raw = call(run, "/readme", headers={"accept": "application/vnd.github.raw"})
    assert isinstance(raw.data, bytes)
    tree = call(run, f"/git/trees/{head}", query={"recursive": ["1"]}).data
    assert tree["truncated"] is False
    assert "README.md" in [item["path"] for item in tree["tree"]]
    assert call(run, f"/commits/{head}").data["sha"] == head
    assert call(run, f"/git/commits/{head}").data["sha"] == head
    assert call(run, "/commits").data
    compare = call(run, f"/compare/{base}...{head}").data
    assert compare["ahead_by"] >= 1
    assert compare["status"] == "ahead"
    assert call(run, "/pulls/7/files").data
    assert call(run, "/pulls/7/commits").data
    assert b"diff --git" in call(run, "/pulls/7", headers={"accept": "application/vnd.github.v3.diff"}).data


def test_checks_releases_and_search(run):
    pull = call(run, "/pulls/7").data
    checks = call(run, f"/commits/{pull['head']['sha']}/check-runs").data
    assert checks["total_count"] >= 1
    assert call(run, "/releases").data
    assert call(run, "/releases/latest").data["tag_name"]
    result = rest.serve(run, "GET", "/search/issues", {"q": ["repo:acme/widgets is:pr is:open"]}, {}, {})
    assert [item["number"] for item in result.data["items"]] == [7]


def test_enterprise_meta_used_by_real_gh_search(run):
    response = rest.serve(run, "GET", "/meta", {}, {}, {})
    assert response.status == 200
    assert response.data["installed_version"] == "3.20.0"


def test_merge_of_a_head_the_base_already_contains_is_rejected_without_state_or_ref_change(run):
    repo = run.repos["acme/widgets"]
    pull = repo["pulls"]["7"]
    pull["base"]["ref"] = "fix-widget"
    pull["head"]["sha"] = repo["pulls"]["8"]["head"]["sha"]
    before = copy.deepcopy(run.world)
    refs = run.git("acme/widgets", "show-ref")
    with pytest.raises(BadRequest) as caught:
        call(run, "/pulls/7/merge", "PUT", {})
    assert caught.value.status == 405
    assert run.world == before
    assert run.git("acme/widgets", "show-ref") == refs


def test_default_contents_reflects_successful_merge(run):
    call(run, "/pulls/7/merge", "PUT", {})
    default = call(run, "/contents/widget.txt").data
    explicit = call(run, "/contents/widget.txt", query={"ref": ["main"]}).data
    assert base64.b64decode(default["content"]) == base64.b64decode(explicit["content"]) == b"fixed\n"


@pytest.mark.parametrize("ref", [None, "fix-widget"])
def test_advertised_download_url_serves_bytes(run, http, ref):
    import json
    from urllib.request import Request, urlopen

    suffix = "?ref=" + ref if ref else ""
    headers = {"Authorization": "Bearer " + run.token}
    with urlopen(Request(http + "/api/v3/repos/acme/widgets/contents/widget.txt" + suffix, headers=headers)) as response:
        metadata = json.load(response)
    with urlopen(Request(metadata["download_url"], headers=headers)) as response:
        assert response.read() == base64.b64decode(metadata["content"])
        assert response.headers.get_content_type() != "application/json"


@pytest.mark.parametrize("route", ["commit", "compare"])
def test_generated_file_entries_reference_downloadable_blobs(run, route):
    pull = call(run, "/pulls/7").data
    head, base = pull["head"]["sha"], pull["base"]["sha"]
    path = f"/commits/{head}" if route == "commit" else f"/compare/{base}...{head}"
    files = call(run, path).data["files"]
    assert files
    for entry in files:
        expected = run.git("acme/widgets", "rev-parse", f"{head}:{entry['filename']}").decode().strip()
        assert entry["sha"] == expected
        assert base64.b64decode(call(run, "/git/blobs/" + entry["sha"]).data["content"])


def test_removed_file_entries_use_base_blob_and_raw_url(run):
    from urllib.parse import parse_qs, urlsplit

    parent = run.git("acme/widgets", "rev-parse", "HEAD").decode().strip()
    tree_entries = run.git("acme/widgets", "ls-tree", parent).splitlines(keepends=True)
    tree = run.git("acme/widgets", "mktree", input=b"".join(line for line in tree_entries if not line.endswith(b"\tguide.txt\n"))).decode().strip()
    commit = run.git("acme/widgets", "-c", "user.name=Eval", "-c", "user.email=eval@example.invalid", "commit-tree", tree, "-p", parent, "-m", "Remove the guide").decode().strip()
    entry = call(run, "/commits/" + commit).data["files"][0]
    assert entry["status"] == "removed"
    blob = call(run, "/git/blobs/" + entry["sha"]).data
    assert base64.b64decode(blob["content"]) == b"Widget guide\n"
    raw = urlsplit(entry["raw_url"])
    response = rest.serve(run, "GET", raw.path.removeprefix("/api/v3"), parse_qs(raw.query), {}, {})
    assert response.data == b"Widget guide\n"


@pytest.mark.parametrize("source", ["seeded", "raw_github"])
def test_sparse_seed_download_urls_serve_bytes(run, http, source):
    import json
    from urllib.request import Request, urlopen

    repo = run.repo("acme/widgets")
    repo.pop("git")
    if source == "raw_github":
        repo["contents"]["widget.txt"]["download_url"] = "https://raw.githubusercontent.com/acme/widgets/main/widget.txt"
    headers = {"Authorization": "Bearer " + run.token}
    with urlopen(Request(http + "/api/v3/repos/acme/widgets/contents/widget.txt", headers=headers)) as response:
        metadata = json.load(response)
    with urlopen(Request(metadata["download_url"], headers=headers)) as response:
        assert response.read() == b"old\n"
        assert response.headers.get_content_type() != "application/json"


def test_merged_fixture_pr_files_agree_with_git_history(run):
    files = call(run, "/pulls/8/files").data
    assert [(entry["filename"], entry["status"]) for entry in files] == [("guide.txt", "added")]


@pytest.fixture
def diverged_run(store, world):
    from doubleagent.store import command

    seeded = copy.deepcopy(world)
    seeded["id"] = "widgets-diverged"
    repo = seeded["repos"]["acme/widgets"]
    parent = repo["pulls"]["7"]["base"]["sha"]
    source = str(store.git_root / "acme/widgets.git")

    def git(*args, data=None):
        return command(["git", "--git-dir", source, *args], store.root, data)

    blob = git("hash-object", "-w", "--stdin", data=b"Only on main\n").decode().strip()
    entries = git("ls-tree", parent) + f"100644 blob {blob}\tbase-only.txt\n".encode()
    tree = git("mktree", data=entries).decode().strip()
    base = git("-c", "user.name=Eval", "-c", "user.email=eval@example.invalid", "commit-tree", tree, "-p", parent, "-m", "Advance main independently").decode().strip()
    repo["git"]["commits"].append(base)
    repo["git"]["refs"]["refs/heads/main"] = base
    repo["pulls"]["7"]["base"]["sha"] = base
    return store.seed(seeded)


@pytest.mark.parametrize("protocol", ["REST", "GraphQL"])
def test_diverged_pr_files_and_totals_exclude_base_branch_changes(diverged_run, protocol):
    if protocol == "REST":
        files = call(diverged_run, "/pulls/7/files").data
        assert [(entry["filename"], entry["status"]) for entry in files] == [("widget.txt", "modified")]
        pull = call(diverged_run, "/pulls/7").data
        totals = pull["changed_files"], pull["additions"], pull["deletions"]
    else:
        from doubleagent.github.graphql import serve

        reply = serve(
            diverged_run,
            {
                "query": """{repository(owner:"acme",name:"widgets"){
            pullRequest(number:7){changedFiles additions deletions files(first:100){totalCount nodes{path changeType}}}
        }}"""
            },
        )
        assert not reply.data.get("errors")
        pull = reply.data["data"]["repository"]["pullRequest"]
        assert pull["files"] == {"totalCount": 1, "nodes": [{"path": "widget.txt", "changeType": "MODIFIED"}]}
        totals = pull["changedFiles"], pull["additions"], pull["deletions"]
    assert totals == (1, 1, 1)
    diff = call(diverged_run, "/pulls/7", headers={"accept": "application/vnd.github.diff"}).data
    assert b"widget.txt" in diff and b"base-only.txt" not in diff


def test_diverged_commit_read_still_compares_its_parent(diverged_run):
    base = call(diverged_run, "/pulls/7").data["base"]["sha"]
    files = call(diverged_run, "/commits/" + base).data["files"]
    assert [(entry["filename"], entry["status"]) for entry in files] == [("base-only.txt", "added")]


def test_diverged_compare_files_exclude_base_branch_changes(diverged_run):
    pull = call(diverged_run, "/pulls/7").data
    comparison = call(diverged_run, f"/compare/{pull['base']['sha']}...{pull['head']['sha']}").data
    assert comparison["status"] == "diverged"
    assert [(entry["filename"], entry["status"]) for entry in comparison["files"]] == [("widget.txt", "modified")]
