"""Search qualifiers and the issue-shaped lists."""

import pytest

from doubleagent.github import rest
from doubleagent.store import Gap
from doubleagent.tests.helpers import call, gql, rest_graphql


def numbers(found):
    return sorted(item["number"] for item in found["items"])


def search(run, q):
    return rest.serve(run, "GET", "/search/issues", {"q": [q]}, None, {}).data


def call_search(run, query):
    from doubleagent.github import rest

    return rest.serve(run, "GET", "/search/issues", {"q": [query]}, None, {}).data["items"]


def test_search_qualifiers_filter_instead_of_being_ignored(run):
    assert numbers(search(run, "repo:acme/widgets is:issue is:open")) == [1, 2]
    assert numbers(search(run, "repo:acme/widgets is:issue label:bug")) == [1]
    assert numbers(search(run, "repo:acme/widgets is:issue -label:bug is:open")) == [2]
    assert numbers(search(run, 'repo:acme/widgets is:issue label:"bug"')) == [1]
    assert numbers(search(run, "repo:acme/widgets is:issue author:mira")) == [1, 2]
    assert numbers(search(run, "repo:acme/widgets author:@me")) == []
    assert numbers(search(run, "repo:acme/widgets is:issue no:assignee is:open")) == [1, 2]
    assert numbers(search(run, "repo:acme/widgets is:pr is:merged")) == [8] or numbers(search(run, "repo:acme/widgets is:pr is:closed")) == [8]
    call(run, "/pulls/7/requested_reviewers", "POST", {"reviewers": ["eval-bot"]})
    assert numbers(search(run, "repo:acme/widgets is:pr review-requested:@me")) == [7]
    assert numbers(search(run, "widget flicker in:title")) == [1, 7]


def test_unsupported_search_qualifiers_are_gaps_not_empty_results(run):
    with pytest.raises(Gap, match="unsupported search qualifier"):
        search(run, "repo:acme/widgets reactions:>5")
    reply = rest_graphql(run, '{ search(query: "repo:acme/widgets reactions:>5", type: ISSUE, first: 5) { issueCount } }')
    assert reply.data["errors"]


def test_graphql_search_uses_the_same_filters(run):
    data = gql(run, '{ search(query: "repo:acme/widgets is:issue label:bug", type: ISSUE, first: 10) { issueCount nodes { ... on Issue { number } } } }')
    assert data["search"]["issueCount"] == 1 and data["search"]["nodes"] == [{"number": 1}]


def test_lists_are_newest_first(run):
    assert [item["number"] for item in call(run, "/issues").data if "pull_request" not in item] == [2, 1]
    assert [item["number"] for item in call(run, "/issues", query={"direction": ["asc"]}).data][:2] == [1, 2]
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { issues(first: 5, states: [OPEN]) { nodes { number } } } }')
    assert [node["number"] for node in data["repository"]["issues"]["nodes"]] == [2, 1]


def test_search_ignores_grouping_parentheses_and_matches_inflections(run):
    def found(query):
        return [item["number"] for item in rest.serve(run, "GET", "/search/issues", {"q": [query]}, None, {}).data["items"]]

    assert found("( flicker ) repo:acme/widgets is:issue") == [1]
    assert found("flickering repo:acme/widgets is:issue") == [1]
    assert found("(flickers) repo:acme/widgets") == [1, 7]
    data = gql(run, '{ search(query: "( flicker ) repo:acme/widgets is:issue", type: ISSUE, first: 5) { issueCount } }')
    assert data["search"]["issueCount"] == 1


def test_search_supports_milestones_dates_comment_counts_and_or(run):
    call(run, "/milestones", "POST", {"title": "Sprint-1"})
    call(run, "/issues/2", "PATCH", {"milestone": 1})
    call(run, "/issues/2/comments", "POST", {"body": "hello"})

    def found(query):
        reply = call_search(run, query)
        return sorted(item["number"] for item in reply)

    assert found("repo:acme/widgets milestone:Sprint-1") == [2]
    assert found("repo:acme/widgets no:milestone is:issue") and 2 not in found("repo:acme/widgets no:milestone is:issue")
    assert 2 in found("repo:acme/widgets comments:>0")
    assert found("repo:acme/widgets created:>2999-01-01") == []
    assert 2 in found("repo:acme/widgets created:2026-01-01..2026-12-31")
    assert found("repo:acme/widgets flickering OR nonexistentword") and found("repo:acme/widgets nonexistentword OR flickering")
    assert found("repo:acme/widgets nonexistentword OR anotherword") == []
