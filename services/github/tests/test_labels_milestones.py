"""Labels and milestones over REST and GraphQL."""

import pytest

from doubleagent.github.graphql import serve as graphql
from doubleagent.store import BadRequest, Gap
from doubleagent.tests.helpers import call, gql


def repo_node(run):
    return gql(run, '{ repository(owner: "acme", name: "widgets") { id } }')["repository"]["id"]


def test_labels_are_added_removed_and_listed(run):
    assert [label["name"] for label in call(run, "/labels").data] == ["bug"]
    added = call(run, "/issues/2/labels", "POST", {"labels": ["bug", "docs"]}).data
    assert [label["name"] for label in added] == ["bug", "docs"]
    assert [label["name"] for label in call(run, "/labels").data] == ["bug", "docs"]
    assert call(run, "/issues/2/labels", "POST", ["docs"]).data == added
    assert [label["name"] for label in call(run, "/issues/2/labels/bug", "DELETE").data] == ["docs"]
    with pytest.raises(Gap):
        call(run, "/issues/2/labels/bug", "DELETE")
    assert call(run, "/labels/docs").data["name"] == "docs"


def test_labels_over_graphql_add_and_remove(run):
    issue_id = gql(run, '{ repository(owner: "acme", name: "widgets") { issue(number: 2) { id } } }')["repository"]["issue"]["id"]
    run.repos["acme/widgets"].setdefault("labels", []).append({"id": 500, "node_id": "L_500", "name": "docs", "color": "0075ca"})
    added = gql(
        run,
        "mutation($input: AddLabelsToLabelableInput!) { addLabelsToLabelable(input: $input) { labelable { ... on Issue { labels(first: 5) { nodes { name } } } } } }",
        input={"labelableId": issue_id, "labelIds": ["L_500", "1"]},
    )
    assert [label["name"] for label in added["addLabelsToLabelable"]["labelable"]["labels"]["nodes"]] == ["docs", "bug"]
    removed = gql(
        run,
        "mutation($input: RemoveLabelsFromLabelableInput!) { removeLabelsFromLabelable(input: $input) { labelable { ... on Issue { labels(first: 5) { nodes { name } } } } } }",
        input={"labelableId": issue_id, "labelIds": ["1"]},
    )
    assert [label["name"] for label in removed["removeLabelsFromLabelable"]["labelable"]["labels"]["nodes"]] == ["docs"]
    reply = graphql(run, {"query": 'mutation { addLabelsToLabelable(input: {labelableId: "%s", labelIds: ["nope"]}) { clientMutationId } }' % issue_id})  # noqa: UP031
    assert reply.data["errors"][0]["extensions"]["type"] == "NOT_FOUND"


def test_label_create_rename_and_delete_propagate_to_issues(run):
    made = call(run, "/labels", "POST", {"name": "docs", "color": "#0075ca", "description": "Docs"})
    assert made.status == 201 and made.data["color"] == "0075ca"
    with pytest.raises(BadRequest, match="already_exists"):
        call(run, "/labels", "POST", {"name": "DOCS"})
    renamed = call(run, "/labels/bug", "PATCH", {"new_name": "defect", "color": "ff0000"}).data
    assert renamed["name"] == "defect" and renamed["color"] == "ff0000"
    assert [label["name"] for label in call(run, "/issues/1").data["labels"]] == ["defect"]
    assert call(run, "/labels/docs", "DELETE").status == 204
    assert [label["name"] for label in call(run, "/labels").data] == ["defect"]
    with pytest.raises(Gap):
        call(run, "/labels/docs", "DELETE")


def test_milestones_are_created_assigned_counted_and_deleted(run):
    made = call(run, "/milestones", "POST", {"title": "v2", "description": "Second", "due_on": "2026-06-01T00:00:00Z"})
    assert made.status == 201 and made.data["number"] == 1 and made.data["open_issues"] == 0
    with pytest.raises(BadRequest, match="already_exists"):
        call(run, "/milestones", "POST", {"title": "V2"})
    call(run, "/issues/2", "PATCH", {"milestone": 1})
    call(run, "/issues", "POST", {"title": "New", "milestone": 1})
    assert call(run, "/issues/2").data["milestone"]["title"] == "v2"
    assert call(run, "/milestones/1").data["open_issues"] == 2
    call(run, "/issues/2", "PATCH", {"state": "closed"})
    assert call(run, "/milestones/1").data["closed_issues"] == 1
    assert [item["number"] for item in call(run, "/issues", query={"milestone": ["1"]}).data] == [call(run, "/issues").data[0]["number"]]
    renamed = call(run, "/milestones/1", "PATCH", {"title": "v2.0", "state": "closed"}).data
    assert renamed["state"] == "closed" and renamed["closed_at"] and call(run, "/issues/2").data["milestone"]["title"] == "v2.0"
    assert call(run, "/milestones").data == [] and len(call(run, "/milestones", query={"state": ["all"]}).data) == 1
    with pytest.raises(BadRequest, match="milestone does not exist"):
        call(run, "/issues/2", "PATCH", {"milestone": 9})
    assert call(run, "/milestones/1", "DELETE").status == 204
    assert call(run, "/issues/2").data["milestone"] is None
    with pytest.raises(Gap):
        call(run, "/milestones/1")


def test_milestones_through_graphql(run):
    call(run, "/milestones", "POST", {"title": "v2"})
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { milestones(first: 5, states: [OPEN]) { nodes { id number title state url openIssueCount } } } }')
    milestone = data["repository"]["milestones"]["nodes"][0]
    assert milestone["state"] == "OPEN" and milestone["title"] == "v2" and milestone["url"].endswith("/milestone/1")
    issue = call(run, "/issues/2").data["node_id"]
    gql(run, "mutation($i: ID!, $m: ID) { updateIssue(input: {id: $i, milestoneId: $m}) { issue { number } } }", i=issue, m=milestone["id"])
    assert call(run, "/issues/2").data["milestone"]["number"] == 1
    shown = gql(run, '{ repository(owner: "acme", name: "widgets") { issue(number: 2) { milestone { title number } } } }')
    assert shown["repository"]["issue"]["milestone"] == {"title": "v2", "number": 1}
    gql(run, "mutation($i: ID!) { updateIssue(input: {id: $i, milestoneId: null}) { issue { number } } }", i=issue)
    assert call(run, "/issues/2").data["milestone"] is None
    created = gql(
        run, 'mutation($r: ID!, $m: ID) { createIssue(input: {repositoryId: $r, title: "T", milestoneId: $m}) { issue { number milestone { number } } } }', r=repo_node(run), m=milestone["id"]
    )
    assert created["createIssue"]["issue"]["milestone"] == {"number": 1}


def test_label_rename_updates_urls_and_carried_labels(run):
    call(run, "/labels", "POST", {"name": "temp", "color": "ededed"})
    call(run, "/issues/2/labels", "POST", {"labels": ["temp"]})
    renamed = call(run, "/labels/temp", "PATCH", {"new_name": "perm"}).data
    assert renamed["name"] == "perm" and renamed["url"].endswith("/labels/perm")
    assert [item["name"] for item in call(run, "/issues/2").data["labels"]] == ["perm"]


def test_milestone_dates_are_validated_and_closed_milestones_have_closed_at(run):
    with pytest.raises(BadRequest, match="due_on"):
        call(run, "/milestones", "POST", {"title": "bad", "due_on": "garbage"})
    made = call(run, "/milestones", "POST", {"title": "done", "state": "closed"}).data
    assert made["closed_at"]


def test_put_replaces_all_labels(run):
    call(run, "/issues/2/labels", "POST", {"labels": ["bug"]})
    assert [item["name"] for item in call(run, "/issues/2/labels", "PUT", {"labels": ["docs", "extra"]}).data] == ["docs", "extra"]
    assert [item["name"] for item in call(run, "/issues/2").data["labels"]] == ["docs", "extra"]


def test_milestone_and_label_issue_connections_and_full_database_id(run):
    call(run, "/milestones", "POST", {"title": "m1"})
    call(run, "/issues/2", "PATCH", {"milestone": 1, "labels": ["bug"]})
    data = gql(
        run,
        '{ repository(owner: "acme", name: "widgets") { milestone(number: 1) { issues(first: 5) { totalCount nodes { number } } } '
        'label(name: "bug") { issues(first: 10, states: [OPEN]) { totalCount } } '
        'filtered: issues(first: 5, filterBy: {milestone: "1"}) { nodes { number } } pullRequest(number: 7) { fullDatabaseId } } }',
    )["repository"]
    assert data["milestone"]["issues"]["totalCount"] == 1 and data["milestone"]["issues"]["nodes"] == [{"number": 2}]
    assert data["label"]["issues"]["totalCount"] >= 1
    assert data["filtered"]["nodes"] == [{"number": 2}]
    assert isinstance(data["pullRequest"]["fullDatabaseId"], str)


def test_removing_an_absent_label_through_graphql_is_a_no_op(run):
    labels = gql(run, '{ repository(owner: "acme", name: "widgets") { labels(first: 5) { nodes { id name } } } }')["repository"]["labels"]["nodes"]
    node = call(run, "/pulls/7").data["node_id"]
    done = gql(run, "mutation($i: ID!, $l: [ID!]!) { removeLabelsFromLabelable(input: {labelableId: $i, labelIds: $l}) { clientMutationId } }", i=node, l=[labels[0]["id"]])
    assert "removeLabelsFromLabelable" in done
