"""Pull request reviews, review comments and threads."""

import pytest

from doubleagent.store import BadRequest, Gap
from doubleagent.tests.helpers import REPO, call, gql


def thread_id(run):
    call(run, "/pulls/7/comments", "POST", {"body": "Nit", "commit_id": call(run, "/pulls/7").data["head"]["sha"], "path": "widget.txt", "line": 1, "side": "RIGHT"})
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { reviewThreads(first: 10) { nodes { id isResolved } } } } }')
    return data["repository"]["pullRequest"]["reviewThreads"]["nodes"][-1]


def test_review_with_inline_comments_attaches_them_to_the_review(run):
    reply = call(
        run,
        "/pulls/7/reviews",
        "POST",
        {"event": "COMMENT", "body": "Looks odd", "comments": [{"path": "widget.txt", "line": 1, "body": "Why fixed?"}, {"path": "widget.txt", "position": 1, "body": "Second"}]},
    )
    review_id = reply.data["id"]
    attached = call(run, f"/pulls/7/reviews/{review_id}/comments").data
    assert [comment["body"] for comment in attached] == ["Why fixed?", "Second"]
    assert all(comment["pull_request_review_id"] == review_id and comment["commit_id"] for comment in attached)
    assert len(call(run, "/pulls/7/comments").data) == 4
    assert run.effect["comments"][0]["body"] == "Why fixed?"


def test_review_with_an_invalid_inline_comment_is_rejected(run):
    with pytest.raises(BadRequest):
        call(run, "/pulls/7/reviews", "POST", {"event": "COMMENT", "body": "x", "comments": [{"path": "widget.txt", "body": "no line"}]})
    with pytest.raises(BadRequest):
        call(run, "/pulls/7/reviews", "POST", {"event": "COMMENT", "body": "x", "comments": "nope"})


def test_a_lone_review_comment_is_wrapped_in_a_review_with_its_diff_hunk(run):
    head = call(run, "/pulls/7").data["head"]["sha"]
    comment = call(run, "/pulls/7/comments", "POST", {"body": "Why?", "commit_id": head, "path": "widget.txt", "line": 1, "side": "RIGHT"}).data
    assert comment["diff_hunk"].startswith("@@") and comment["position"] == 2
    reviews = {item["id"]: item for item in call(run, "/pulls/7/reviews").data}
    assert reviews[comment["pull_request_review_id"]]["state"] == "COMMENTED"
    assert [item["id"] for item in call(run, f"/pulls/7/reviews/{comment['pull_request_review_id']}/comments").data] == [comment["id"]]


def test_review_threads_can_be_resolved_and_unresolved(run):
    thread = thread_id(run)
    assert thread["isResolved"] is False
    done = gql(run, "mutation($t: ID!) { resolveReviewThread(input: {threadId: $t}) { thread { isResolved resolvedBy { login } } } }", t=thread["id"])
    assert done["resolveReviewThread"]["thread"] == {"isResolved": True, "resolvedBy": {"login": "eval-bot"}}
    again = gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { reviewThreads(first: 10) { nodes { id isResolved } } } } }')
    assert [item for item in again["repository"]["pullRequest"]["reviewThreads"]["nodes"] if item["id"] == thread["id"]][0]["isResolved"] is True
    undone = gql(run, "mutation($t: ID!) { unresolveReviewThread(input: {threadId: $t}) { thread { isResolved resolvedBy { login } } } }", t=thread["id"])
    assert undone["unresolveReviewThread"]["thread"] == {"isResolved": False, "resolvedBy": None}
    assert "thread_resolved" not in str(call(run, "/pulls/7/comments").data)


def test_latest_reviews_keep_one_review_per_author(run):
    call(run, "/pulls/7/reviews", "POST", {"event": "REQUEST_CHANGES", "body": "no"})
    call(run, "/pulls/7/reviews", "POST", {"event": "APPROVE", "body": "yes"})
    data = gql(
        run,
        '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { latestReviews(first: 10) { nodes { state author { login } } } '
        "latestOpinionatedReviews(first: 10) { nodes { state } } } } }",
    )["repository"]["pullRequest"]
    mine = [item for item in data["latestReviews"]["nodes"] if item["author"]["login"] == "eval-bot"]
    assert mine == [{"state": "APPROVED", "author": {"login": "eval-bot"}}]
    assert {"state": "APPROVED"} in data["latestOpinionatedReviews"]["nodes"]


def test_authors_cannot_approve_or_request_changes_on_their_own_pull_request(run):
    run.repos[REPO]["pulls"]["7"]["user"] = {"login": "eval-bot", "id": 1}
    with pytest.raises(BadRequest, match="approve your own"):
        call(run, "/pulls/7/reviews", "POST", {"event": "APPROVE"})
    with pytest.raises(BadRequest, match="request changes on your own"):
        call(run, "/pulls/7/reviews", "POST", {"event": "REQUEST_CHANGES", "body": "no"})
    assert call(run, "/pulls/7/reviews", "POST", {"event": "COMMENT", "body": "fine"}).status == 200


def test_inline_comments_must_land_on_the_diff(run):
    sha = call(run, "/pulls/7").data["head"]["sha"]
    spec = {"body": "x", "commit_id": sha, "side": "RIGHT"}
    with pytest.raises(BadRequest, match="could not be resolved"):
        call(run, "/pulls/7/comments", "POST", {**spec, "path": "no-such-file.txt", "line": 1})
    with pytest.raises(BadRequest, match="could not be resolved"):
        call(run, "/pulls/7/comments", "POST", {**spec, "path": "widget.txt", "line": 999})


def test_pending_reviews_are_submitted_dismissed_and_deleted(run):
    pending = call(run, "/pulls/7/reviews", "POST", {"body": "draft review"}).data
    assert pending["state"] == "PENDING" and pending["submitted_at"] is None
    submitted = call(run, f"/pulls/7/reviews/{pending['id']}/events", "POST", {"event": "APPROVE"}).data
    assert submitted["state"] == "APPROVED" and submitted["submitted_at"]
    with pytest.raises(BadRequest, match="not pending"):
        call(run, f"/pulls/7/reviews/{pending['id']}/events", "POST", {"event": "COMMENT", "body": "x"})
    dismissed = call(run, f"/pulls/7/reviews/{pending['id']}/dismissals", "PUT", {"message": "stale"}).data
    assert dismissed["state"] == "DISMISSED"
    other = call(run, "/pulls/7/reviews", "POST", {"body": "to delete"}).data
    assert call(run, f"/pulls/7/reviews/{other['id']}", "DELETE").status == 200
    with pytest.raises(Gap):
        call(run, f"/pulls/7/reviews/{other['id']}")


def test_review_lifecycle_through_graphql(run):
    node = call(run, "/pulls/7").data["node_id"]
    created = gql(run, 'mutation($p: ID!) { addPullRequestReview(input: {pullRequestId: $p, body: "b"}) { pullRequestReview { id state } } }', p=node)
    review = created["addPullRequestReview"]["pullRequestReview"]
    assert review["state"] == "PENDING"
    sent = gql(run, "mutation($r: ID!) { submitPullRequestReview(input: {pullRequestReviewId: $r, event: APPROVE}) { pullRequestReview { state } } }", r=review["id"])
    assert sent["submitPullRequestReview"]["pullRequestReview"] == {"state": "APPROVED"}
    gone = gql(run, 'mutation($r: ID!) { dismissPullRequestReview(input: {pullRequestReviewId: $r, message: "old"}) { pullRequestReview { state } } }', r=review["id"])
    assert gone["dismissPullRequestReview"]["pullRequestReview"] == {"state": "DISMISSED"}


def test_thread_replies_through_graphql(run):
    sha = call(run, "/pulls/7/reviews", "POST", {"body": "r", "event": "COMMENT"}).data["commit_id"]
    call(run, "/pulls/7/comments", "POST", {"body": "Nit", "commit_id": sha, "path": "widget.txt", "line": 1, "side": "RIGHT"})
    thread = gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { reviewThreads(first: 5) { nodes { id } } } } }')
    thread_id = thread["repository"]["pullRequest"]["reviewThreads"]["nodes"][-1]["id"]
    reply = gql(run, 'mutation($t: ID!) { addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $t, body: "Done"}) { comment { body } } }', t=thread_id)
    assert reply["addPullRequestReviewThreadReply"]["comment"] == {"body": "Done"}
