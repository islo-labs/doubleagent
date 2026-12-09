"""Issues: lifecycle, lists, filters, locks and people."""

import pytest

from doubleagent.github import rest
from doubleagent.github.graphql import serve as graphql
from doubleagent.store import BadRequest
from doubleagent.tests.helpers import call, gql, rest_graphql


def test_issue_and_pull_urls_are_page_urls_even_when_the_world_omits_them(run):
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { issue(number: 1) { url } pullRequest(number: 8) { url } url } }')
    base = run.base_url
    assert data["repository"]["issue"]["url"] == f"{base}/acme/widgets/issues/1"
    assert data["repository"]["pullRequest"]["url"] == f"{base}/acme/widgets/pull/8"
    assert data["repository"]["url"].endswith("/acme/widgets")


def test_issue_timeline_lists_comments_and_reviews_in_order(run):
    events = call(run, "/issues/7/timeline").data
    assert {event["event"] for event in events} == {"commented", "reviewed", "line-commented"}
    assert [event.get("created_at") or event.get("submitted_at") for event in events] == sorted(event.get("created_at") or event.get("submitted_at") for event in events)


def test_issue_create_update_close_reopen_over_rest(run):
    created = call(run, "/issues", "POST", {"title": "New bug", "body": "details", "labels": ["bug", "regression"]})
    assert created.status == 201 and created.data["number"] == 9 and created.data["state"] == "open"
    assert [label["name"] for label in created.data["labels"]] == ["bug", "regression"]
    assert created.data["html_url"].endswith("/acme/widgets/issues/9")
    assert call(run, "/issues/9").data["title"] == "New bug"
    closed = call(run, "/issues/9", "PATCH", {"state": "closed", "state_reason": "not_planned"}).data
    assert closed["closed_at"] and closed["state_reason"] == "not_planned"
    reopened = call(run, "/issues/9", "PATCH", {"state": "open"}).data
    assert reopened["closed_at"] is None and reopened["state_reason"] == "reopened"
    with pytest.raises(BadRequest):
        call(run, "/issues", "POST", {"title": " "})
    with pytest.raises(BadRequest):
        call(run, "/issues/9", "PATCH", {"title": ""})


def test_issue_lifecycle_over_graphql(run):
    repository_id = gql(run, '{ repository(owner: "acme", name: "widgets") { id } }')["repository"]["id"]
    label_id = gql(run, '{ repository(owner: "acme", name: "widgets") { labels(first: 5) { nodes { id name } } } }')["repository"]["labels"]["nodes"][0]["id"]
    created = gql(
        run,
        "mutation($input: CreateIssueInput!) { createIssue(input: $input) { issue { id number title url state labels(first: 5) { nodes { name } } } } }",
        input={"repositoryId": repository_id, "title": "From gh", "body": "text", "labelIds": [label_id]},
    )["createIssue"]["issue"]
    assert created["number"] == 9 and created["url"].endswith("/acme/widgets/issues/9") and created["labels"]["nodes"] == [{"name": "bug"}]
    closed = gql(run, "mutation($input: CloseIssueInput!) { closeIssue(input: $input) { issue { state } } }", input={"issueId": created["id"], "stateReason": "NOT_PLANNED"})
    assert closed["closeIssue"]["issue"]["state"] == "CLOSED"
    assert run.repos["acme/widgets"]["issues"]["9"]["state_reason"] == "not_planned"
    reopened = gql(run, "mutation($input: ReopenIssueInput!) { reopenIssue(input: $input) { issue { state } } }", input={"issueId": created["id"]})
    assert reopened["reopenIssue"]["issue"]["state"] == "OPEN"
    updated = gql(run, "mutation($input: UpdateIssueInput!) { updateIssue(input: $input) { issue { title body } } }", input={"id": created["id"], "title": "Renamed", "body": "new"})
    assert updated["updateIssue"]["issue"] == {"title": "Renamed", "body": "new"}


def test_issue_state_reason_is_a_graphql_enum(run):
    node = call(run, "/issues/1").data["node_id"]
    gql(run, "mutation($id: ID!) { closeIssue(input: {issueId: $id}) { issue { id } } }", id=node)
    read = '{ repository(owner: "acme", name: "widgets") { issue(number: 1) { state stateReason } } }'
    assert gql(run, read)["repository"]["issue"] == {"state": "CLOSED", "stateReason": "COMPLETED"}
    gql(run, "mutation($id: ID!) { reopenIssue(input: {issueId: $id}) { issue { id } } }", id=node)
    assert gql(run, read)["repository"]["issue"]["state"] == "OPEN"


def test_assignees_and_requested_reviewers_use_known_users(run):
    added = call(run, "/issues/2/assignees", "POST", {"assignees": ["mira", "eval-bot", "mira"]})
    assert added.status == 201 and [u["login"] for u in added.data["assignees"]] == ["mira", "eval-bot"]
    removed = call(run, "/issues/2/assignees", "DELETE", {"assignees": ["mira"]}).data
    assert [u["login"] for u in removed["assignees"]] == ["eval-bot"]
    with pytest.raises(BadRequest, match="nobody"):
        call(run, "/issues/2/assignees", "POST", {"assignees": ["nobody"]})
    requested = call(run, "/pulls/7/requested_reviewers", "POST", {"reviewers": ["teo"]})
    assert requested.status == 201 and [u["login"] for u in requested.data["requested_reviewers"]] == ["teo"]
    assert gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { reviewRequests(first: 5) { nodes { requestedReviewer { ... on User { login } } } } } } }')
    call(run, "/pulls/7/requested_reviewers", "DELETE", {"reviewers": ["teo"]})
    assert call(run, "/pulls/7").data["requested_reviewers"] == []


def test_graphql_assignment_mutations_and_create_issue_with_assignees(run):
    people = gql(run, '{ repository(owner: "acme", name: "widgets") { assignableUsers(first: 10) { nodes { id login } } } }')
    by_login = {user["login"]: user for user in people["repository"]["assignableUsers"]["nodes"]}
    ids = {"a": by_login["mira"], "b": by_login["teo"]}
    node = call(run, "/issues/2").data["node_id"]
    gql(run, "mutation($i: ID!, $u: [ID!]!) { addAssigneesToAssignable(input: {assignableId: $i, assigneeIds: $u}) { clientMutationId } }", i=node, u=[ids["a"]["id"], ids["b"]["id"]])
    assert [u["login"] for u in call(run, "/issues/2").data["assignees"]] == ["mira", "teo"]
    gql(run, "mutation($i: ID!, $u: [ID!]!) { removeAssigneesFromAssignable(input: {assignableId: $i, assigneeIds: $u}) { clientMutationId } }", i=node, u=[ids["a"]["id"]])
    assert [u["login"] for u in call(run, "/issues/2").data["assignees"]] == ["teo"]
    repo = gql(run, '{ repository(owner: "acme", name: "widgets") { id } }')["repository"]["id"]
    made = gql(run, 'mutation($r: ID!, $u: [ID!]) { createIssue(input: {repositoryId: $r, title: "Mine", assigneeIds: $u, projectIds: []}) { issue { number } } }', r=repo, u=[ids["a"]["id"]])[
        "createIssue"
    ]["issue"]["number"]
    assert [u["login"] for u in call(run, f"/issues/{made}").data["assignees"]] == ["mira"]


def test_graphql_issue_lists_filter_by_label_and_person(run):
    data = gql(
        run,
        '{ repository(owner: "acme", name: "widgets") { bugs: issues(first: 10, labels: ["bug"]) { nodes { number } } '
        'mine: issues(first: 10, filterBy: {createdBy: "teo"}, states: [CLOSED]) { nodes { number } } } }',
    )
    assert [n["number"] for n in data["repository"]["bugs"]["nodes"]] == [1]
    assert [n["number"] for n in data["repository"]["mine"]["nodes"]] == [3]
    reply = rest_graphql(run, '{ repository(owner: "acme", name: "widgets") { issues(first: 5, filterBy: {viewerSubscribed: true}) { nodes { number } } } }')
    assert reply.data["errors"]


def test_update_issue_replaces_assignees_and_labels_through_graphql(run):
    people = gql(run, '{ repository(owner: "acme", name: "widgets") { assignableUsers(first: 10) { nodes { id login } } labels(first: 10) { nodes { id name } } } }')["repository"]
    ids = {user["login"]: user["id"] for user in people["assignableUsers"]["nodes"]}
    label = people["labels"]["nodes"][0]
    node = call(run, "/issues/2").data["node_id"]
    mutation = "mutation($i: ID!, $a: [ID!], $l: [ID!]) { updateIssue(input: {id: $i, assigneeIds: $a, labelIds: $l}) { issue { number } } }"
    gql(run, mutation, i=node, a=[ids["eval-bot"]], l=[label["id"]])
    issue = call(run, "/issues/2").data
    assert [u["login"] for u in issue["assignees"]] == ["eval-bot"] and [item["name"] for item in issue["labels"]] == [label["name"]]
    gql(run, mutation, i=node, a=[], l=[])
    issue = call(run, "/issues/2").data
    assert issue["assignees"] == [] and issue["labels"] == []


def test_issue_lists_and_search_use_the_issue_shape_for_pull_requests(run):
    listed = {item["number"]: item for item in call(run, "/issues", query={"state": ["all"]}).data}
    assert "pull_request" in listed[7] and "pull_request" not in listed[1]
    assert listed[7]["url"].endswith("/issues/7") and listed[7]["pull_request"]["url"].endswith("/pulls/7")
    assert "head" not in listed[7] and "base" not in listed[7] and listed[7]["repository_url"].endswith("/repos/acme/widgets")
    found = rest.serve(run, "GET", "/search/issues", {"q": ["repo:acme/widgets is:pr is:open"]}, None, {}).data["items"]
    assert [item["number"] for item in found] == [7] and found[0]["repository_url"].endswith("/repos/acme/widgets")
    assert found[0]["pull_request"]["html_url"].endswith("/pull/7") and found[0]["html_url"].endswith("/pull/7")


def test_closed_issue_without_a_reason_reads_as_completed(run):
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { issue(number: 3) { stateReason } } }')
    assert data["repository"]["issue"]["stateReason"] == "COMPLETED"
    call(run, "/issues/1", "PATCH", {"state": "closed"})
    assert call(run, "/issues/1").data["state_reason"] == "completed"


def test_issues_can_be_locked_and_unlocked(run):
    assert call(run, "/issues/2/lock", "PUT", {"lock_reason": "off-topic"}).status == 204
    issue = call(run, "/issues/2").data
    assert issue["locked"] is True and issue["active_lock_reason"] == "off-topic"
    assert call(run, "/issues/2/lock", "DELETE").status == 204
    assert call(run, "/issues/2").data["locked"] is False
    node = call(run, "/pulls/7").data["node_id"]
    gql(run, "mutation($i: ID!) { lockLockable(input: {lockableId: $i, lockReason: SPAM}) { lockedRecord { locked } } }", i=node)
    assert call(run, "/pulls/7").data["locked"] is True and call(run, "/pulls/7").data["active_lock_reason"] == "spam"
    gql(run, "mutation($i: ID!) { unlockLockable(input: {lockableId: $i}) { unlockedRecord { locked } } }", i=node)
    assert call(run, "/pulls/7").data["locked"] is False


def test_pull_request_comments_can_be_edited_and_deleted_through_graphql(run):
    comment = gql(run, 'mutation($i: ID!) { addComment(input: {subjectId: $i, body: "first"}) { commentEdge { node { id url } } } }', i=call(run, "/pulls/7").data["node_id"])["addComment"][
        "commentEdge"
    ]["node"]
    assert "/pull/7#issuecomment-" in comment["url"]
    edited = gql(run, 'mutation($i: ID!) { updateIssueComment(input: {id: $i, body: "second"}) { issueComment { body } } }', i=comment["id"])
    assert edited["updateIssueComment"]["issueComment"] == {"body": "second"}
    assert call(run, "/issues/7/comments").data[-1]["body"] == "second"
    gql(run, "mutation($i: ID!) { deleteIssueComment(input: {id: $i}) { clientMutationId } }", i=comment["id"])
    assert all(item["body"] != "second" for item in call(run, "/issues/7/comments").data)
    blank = graphql(run, {"query": 'mutation($i: ID!) { updateIssueComment(input: {id: $i, body: " "}) { issueComment { body } } }', "variables": {"i": comment["id"]}})
    assert blank.data["errors"]


def test_issue_status_filters_by_mention(run):
    call(run, "/issues/2/comments", "POST", {"body": "ping @mira"})
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { issues(first: 10, filterBy: {mentioned: "mira"}) { nodes { number } } } }')
    assert 2 in [item["number"] for item in data["repository"]["issues"]["nodes"]]
    none = gql(run, '{ repository(owner: "acme", name: "widgets") { issues(first: 10, filterBy: {mentioned: "nobody-here"}) { nodes { number } } } }')
    assert none["repository"]["issues"]["nodes"] == []


def test_issue_list_filters(run):
    call(run, "/issues/2", "PATCH", {"assignees": ["mira"], "labels": ["bug"]})
    assert [item["number"] for item in call(run, "/issues", query={"assignee": ["mira"]}).data] == [2]
    assert 2 in [item["number"] for item in call(run, "/issues", query={"labels": ["bug"]}).data]
    assert call(run, "/issues", query={"labels": ["bug,no-such-label"]}).data == []
    assert call(run, "/issues", query={"assignee": ["none"]}).data
    assert 2 not in [item["number"] for item in call(run, "/issues", query={"assignee": ["none"]}).data]
    assert call(run, "/issues", query={"since": ["2999-01-01T00:00:00Z"]}).data == []
    assert call(run, "/issues", query={"creator": ["nobody"]}).data == []


def test_closing_and_reopening_through_rest_sets_the_state_reason(run):
    assert call(run, "/issues/2", "PATCH", {"state": "closed"}).data["state_reason"] == "completed"
    assert call(run, "/issues/2", "PATCH", {"state": "open"}).data["state_reason"] == "reopened"
