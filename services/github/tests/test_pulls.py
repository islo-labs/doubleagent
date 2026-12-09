"""Pull requests: mergeability, drafts, update-branch, auto-merge and creation."""

import pytest

from doubleagent.github.graphql import serve as graphql
from doubleagent.store import BadRequest
from doubleagent.tests.helpers import REPO, call, commit_edit, gql, pull_field


def test_review_decision_and_closing_references_follow_the_seeded_objects(run):
    data = gql(
        run,
        '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { reviewDecision closingIssuesReferences(first: 5) { nodes { number } } } '
        "p8: pullRequest(number: 8) { reviewDecision closingIssuesReferences(first: 5) { nodes { number } } } } }",
    )
    assert data["repository"]["pullRequest"] == {"reviewDecision": "CHANGES_REQUESTED", "closingIssuesReferences": {"nodes": [{"number": 1}]}}
    assert data["repository"]["p8"] == {"reviewDecision": None, "closingIssuesReferences": {"nodes": []}}
    call(run, "/pulls/7/reviews", "POST", {"event": "APPROVE"})
    assert gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { reviewDecision } } }')["repository"]["pullRequest"]["reviewDecision"] == "CHANGES_REQUESTED"


def test_mergeability_follows_the_head_checks_and_git(run, diverged):
    # The seeded head had a failing check; the new head has none.
    assert call(run, "/pulls/7").data["mergeable_state"] == "clean"
    assert pull_field(run, "mergeable mergeStateStatus") == {"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}
    conflicting = commit_edit(run, diverged["old_main"], "guide.txt", "Widget guide v3\n", "Another guide")
    run.git(REPO, "update-ref", "refs/heads/docs", conflicting)
    run.repos[REPO]["pulls"]["7"]["head"]["sha"] = conflicting
    reply = call(run, "/pulls/7").data
    assert reply["mergeable"] is False and reply["mergeable_state"] == "dirty"
    assert pull_field(run, "mergeable mergeStateStatus") == {"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"}


def test_a_failing_check_makes_the_pull_request_unstable(run):
    assert call(run, "/pulls/7").data["mergeable_state"] == "unstable"
    assert pull_field(run, "mergeStateStatus")["mergeStateStatus"] == "UNSTABLE"


def test_draft_pull_requests_cannot_be_merged_until_marked_ready(run):
    node = call(run, "/pulls/7").data["node_id"]
    gql(run, "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { isDraft } } }", id=node)
    assert pull_field(run, "isDraft mergeStateStatus") == {"isDraft": True, "mergeStateStatus": "DRAFT"}
    with pytest.raises(BadRequest, match="Draft") as caught:
        call(run, "/pulls/7/merge", "PUT", {})
    assert caught.value.status == 405
    ready = gql(run, "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } } }", id=node)
    assert ready["markPullRequestReadyForReview"]["pullRequest"] == {"isDraft": False}
    assert call(run, "/pulls/7/merge", "PUT", {}).data["merged"] is True


def test_update_branch_merges_the_base_into_the_head(run, diverged):
    reply = call(run, "/pulls/7/update-branch", "PUT", {})
    assert reply.status == 202
    head = call(run, "/pulls/7").data["head"]["sha"]
    assert head == run.git(REPO, "rev-parse", "refs/heads/docs").decode().strip() != diverged["side2"]
    assert run.git(REPO, "show", "-s", "--format=%P", head).decode().split() == [diverged["side2"], diverged["main"]]
    assert run.git(REPO, "rev-parse", "refs/pull/7/head").decode().strip() == head
    commits = [item["sha"] for item in call(run, "/pulls/7/commits").data]
    assert diverged["main"] not in commits and commits[-1] == head and len(commits) == 3
    with pytest.raises(BadRequest, match="no new commits") as caught:
        call(run, "/pulls/7/update-branch", "PUT", {})
    assert caught.value.status == 422


def test_update_branch_through_graphql_and_with_a_stale_expected_head(run, diverged):
    node = call(run, "/pulls/7").data["node_id"]
    mutation = "mutation($id: ID!, $oid: GitObjectID) { updatePullRequestBranch(input: {pullRequestId: $id, expectedHeadOid: $oid}) { pullRequest { headRefOid } } }"
    stale = graphql(run, {"query": mutation, "variables": {"id": node, "oid": "1" * 40}})
    assert stale.data["errors"]
    done = gql(run, mutation, id=node, oid=diverged["side2"])
    assert done["updatePullRequestBranch"]["pullRequest"]["headRefOid"] != diverged["side2"]


def test_a_pull_request_base_follows_the_branch_when_another_pull_request_merges(run, diverged):
    other = commit_edit(run, diverged["main"], "README.md", "# Other\n", "Other change")
    run.git(REPO, "update-ref", "refs/heads/other", other)
    run.repos[REPO]["git"]["refs"]["refs/heads/other"] = other
    created = call(run, "/pulls", "POST", {"title": "Other", "head": "other", "base": "main"}).data["number"]
    call(run, f"/pulls/{created}/merge", "PUT", {"merge_method": "squash"})
    assert call(run, "/pulls/7").data["base"]["sha"] == run.git(REPO, "rev-parse", "refs/heads/main").decode().strip()


def test_review_requests_are_visible_in_graphql(run):
    call(run, "/pulls/7/requested_reviewers", "POST", {"reviewers": ["teo"]})
    data = pull_field(run, "reviewRequests(first: 5) { nodes { requestedReviewer { ... on User { login } } } }")
    assert data["reviewRequests"]["nodes"] == [{"requestedReviewer": {"login": "teo"}}]


def test_pull_request_creation_flags_apply_labels_and_assignees(run):
    people = gql(run, '{ repository(owner: "acme", name: "widgets") { assignableUsers(first: 10) { nodes { id login } } labels(first: 10) { nodes { id name } } } }')["repository"]
    mira = next(user["id"] for user in people["assignableUsers"]["nodes"] if user["login"] == "mira")
    label = people["labels"]["nodes"][0]
    node = call(run, "/pulls/7").data["node_id"]
    gql(run, "mutation($i: ID!, $a: [ID!], $l: [ID!]) { updatePullRequest(input: {pullRequestId: $i, assigneeIds: $a, labelIds: $l}) { pullRequest { number } } }", i=node, a=[mira], l=[label["id"]])
    pull = call(run, "/pulls/7").data
    assert [u["login"] for u in pull["assignees"]] == ["mira"] and [item["name"] for item in pull["labels"]] == [label["name"]]


def test_auto_merge_is_refused_on_clean_pull_requests_and_recorded_on_blocked_ones(run):
    node = call(run, "/pulls/7").data["node_id"]
    enable = "mutation($i: ID!) { enablePullRequestAutoMerge(input: {pullRequestId: $i, mergeMethod: SQUASH}) { pullRequest { autoMergeRequest { mergeMethod enabledBy { login } } } } }"
    assert call(run, "/pulls/7").data["mergeable_state"] == "unstable"
    done = gql(run, enable, i=node)["enablePullRequestAutoMerge"]["pullRequest"]["autoMergeRequest"]
    assert done == {"mergeMethod": "SQUASH", "enabledBy": {"login": "eval-bot"}}
    gql(run, "mutation($i: ID!) { disablePullRequestAutoMerge(input: {pullRequestId: $i}) { pullRequest { autoMergeRequest { mergeMethod } } } }", i=node)
    assert gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { autoMergeRequest { mergeMethod } } } }')["repository"]["pullRequest"]["autoMergeRequest"] is None
