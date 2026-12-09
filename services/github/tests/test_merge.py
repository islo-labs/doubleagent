"""Merge, squash and rebase build real commits in the run's private repository."""

import copy

import pytest

from doubleagent.github import rest
from doubleagent.github.graphql import serve as graphql
from doubleagent.store import BadRequest
from doubleagent.tests.helpers import commit_edit

REPO = "acme/widgets"


def call(run, path, method="GET", body=None, query=None):
    return rest.serve(run, method, f"/repos/{REPO}{path}", query or {}, body, {})


def show(run, ref, fmt):
    return run.git(REPO, "show", "-s", f"--format={fmt}", ref).decode().strip()


def blob(run, ref, path):
    return run.git(REPO, "show", f"{ref}:{path}").decode()


def test_merge_method_creates_a_merge_commit_with_both_parents(run, diverged):
    reply = call(run, "/pulls/7/merge", "PUT", {"merge_method": "merge"})
    tip = reply.data["sha"]
    assert run.git(REPO, "rev-parse", "refs/heads/main").decode().strip() == tip
    assert show(run, tip, "%P").split() == [diverged["main"], diverged["side2"]]
    assert show(run, tip, "%s") == "Merge pull request #7 from acme/docs"
    assert blob(run, tip, "guide.txt") == "Widget guide v2\n" and "Even more" in blob(run, tip, "README.md")
    assert show(run, tip, "%cn") == "Eval Bot" and show(run, tip, "%cI") == "2026-01-02T03:04:05Z"
    pull = call(run, "/pulls/7").data
    assert pull["merged"] and pull["merge_commit_sha"] == tip and pull["merged_by"]["login"] == "eval-bot"


def test_squash_method_creates_one_commit_with_the_pull_request_title(run, diverged):
    tip = call(run, "/pulls/7/merge", "PUT", {"merge_method": "squash"}).data["sha"]
    assert show(run, tip, "%P").split() == [diverged["main"]]
    assert show(run, tip, "%s") == "Fix widget flicker (#7)" and show(run, tip, "%b") == "Fixes #1"
    assert blob(run, tip, "guide.txt") == "Widget guide v2\n" and "Even more" in blob(run, tip, "README.md")
    assert diverged["side"] not in run.git(REPO, "rev-list", "refs/heads/main").decode()


def test_commit_title_and_message_override_the_default_text(run, diverged):
    tip = call(run, "/pulls/7/merge", "PUT", {"merge_method": "squash", "commit_title": "Docs", "commit_message": "Because."}).data["sha"]
    assert show(run, tip, "%s") == "Docs (#7)" and show(run, tip, "%b") == "Because."


def test_rebase_method_replays_each_commit_keeping_authors(run, diverged):
    tip = call(run, "/pulls/7/merge", "PUT", {"merge_method": "rebase"}).data["sha"]
    history = run.git(REPO, "rev-list", "--reverse", f"{diverged['main']}..{tip}").decode().split()
    assert [show(run, sha, "%s") for sha in history] == ["Describe widgets", "Describe widgets further"]
    assert show(run, history[0], "%P") == diverged["main"] and show(run, history[1], "%P") == history[0]
    assert {show(run, sha, "%an") for sha in history} == {"Teo"} and {show(run, sha, "%cn") for sha in history} == {"Eval Bot"}
    assert history[-1] != diverged["side2"] and blob(run, tip, "guide.txt") == "Widget guide v2\n"


def test_conflicting_merge_is_rejected_without_state_or_ref_change(run, diverged):
    conflicting = commit_edit(run, diverged["old_main"], "guide.txt", "Widget guide v3\n", "Another guide")
    run.git(REPO, "update-ref", "refs/heads/docs", conflicting)
    pull = run.repos[REPO]["pulls"]["7"]
    pull["head"]["sha"] = conflicting
    for method in ("merge", "squash", "rebase"):
        before, refs = copy.deepcopy(run.world), run.git(REPO, "show-ref")
        with pytest.raises(BadRequest) as caught:
            call(run, "/pulls/7/merge", "PUT", {"merge_method": method})
        assert caught.value.status == 405 and "conflict" in str(caught.value)
        assert run.world == before and run.git(REPO, "show-ref") == refs


def test_merging_into_the_default_branch_closes_the_issues_it_fixes(run, diverged):
    assert call(run, "/issues/1").data["state"] == "open"
    call(run, "/pulls/7/merge", "PUT", {"merge_method": "squash"})
    issue = call(run, "/issues/1").data
    assert issue["state"] == "closed" and issue["state_reason"] == "completed" and issue["closed_at"]
    assert run.effect["closed_issues"] == [1]


def test_merging_into_another_branch_closes_nothing(run, diverged):
    run.git(REPO, "update-ref", "refs/heads/release", diverged["main"])
    run.repos[REPO]["pulls"]["7"]["base"]["ref"] = "release"
    call(run, "/pulls/7/merge", "PUT", {"merge_method": "merge"})
    assert call(run, "/issues/1").data["state"] == "open"


def test_graphql_merge_pull_request_reports_the_merge_commit(run, diverged):
    node = run.repos[REPO]["pulls"]["7"]["node_id"]
    done = graphql(
        run,
        {
            "query": "mutation($id: ID!) { mergePullRequest(input: {pullRequestId: $id, mergeMethod: SQUASH}) { pullRequest { merged mergeCommit { oid } mergedBy { login } } } }",
            "variables": {"id": node},
        },
    )
    assert "errors" not in done.data, done.data
    merged = done.data["data"]["mergePullRequest"]["pullRequest"]
    assert merged["merged"] and merged["mergedBy"] == {"login": "eval-bot"}
    assert merged["mergeCommit"]["oid"] == run.git(REPO, "rev-parse", "refs/heads/main").decode().strip()


def test_refs_can_be_created_listed_and_deleted(run):
    main = call(run, "/git/ref/heads/main").data["object"]["sha"]
    created = call(run, "/git/refs", "POST", {"ref": "refs/heads/topic", "sha": main})
    assert created.status == 201 and created.data["object"]["sha"] == main
    assert run.repos[REPO]["git"]["refs"]["refs/heads/topic"] == main
    assert {item["ref"] for item in call(run, "/git/matching-refs/heads/").data} == {"refs/heads/main", "refs/heads/fix-widget", "refs/heads/topic"}
    with pytest.raises(BadRequest, match="already exists"):
        call(run, "/git/refs", "POST", {"ref": "refs/heads/topic", "sha": main})
    with pytest.raises(BadRequest, match="does not exist"):
        call(run, "/git/refs", "POST", {"ref": "refs/heads/other", "sha": "0" * 40})
    assert call(run, "/git/refs/heads/topic", "DELETE").status == 204
    assert "refs/heads/topic" not in run.repos[REPO]["git"]["refs"]
    with pytest.raises(BadRequest, match="does not exist"):
        call(run, "/git/refs/heads/topic", "DELETE")
    for protected in ("heads/main", "pull/7/head"):
        with pytest.raises(BadRequest, match="cannot be deleted"):
            call(run, f"/git/refs/{protected}", "DELETE")
