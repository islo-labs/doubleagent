"""The same real-curl read contracts target live Linear or a synthetic HTTPS run.

LINEAR_GROUNDING_TOKEN selects live mode and LINEAR_GROUNDING_ISSUE names a readable issue.
Live mode is strictly read-only; it neither records tenant values nor performs mutations.
"""

import json
import os
import subprocess
from dataclasses import dataclass, field

import pytest

from linear.fixtures import ISSUE, build


@dataclass
class Client:
    url: str
    token: str = field(repr=False)
    live: bool = False

    def __call__(self, query, variables=None, operation=None):
        # The credential stays in curl's stdin, never argv, files or captured output.
        config = f'url = "{self.url}"\nheader = "{"Authorization" if self.live else "X-Doubleagent-Run-Token"}: {"Bearer " if self.live else ""}{self.token}"\n'
        args = ["curl", "--silent", "--show-error", "--max-time", "15", "--noproxy", "*", "--config", "-", "--header", "Content-Type: application/json"]
        args += ["--data-binary", json.dumps({"query": query, "variables": variables or {}, "operationName": operation})]
        result = subprocess.run(args, input=config, text=True, capture_output=True, check=True)
        return json.loads(result.stdout)


@pytest.fixture
def target(store, http):
    token = os.environ.get("LINEAR_GROUNDING_TOKEN")
    if token:
        return Client("https://api.linear.app/graphql", token, live=True), os.environ["LINEAR_GROUNDING_ISSUE"]
    run = store.seed(build())
    return Client(http + "/graphql", run.token), ISSUE


def data(reply):
    assert "errors" not in reply, reply.get("errors")
    return reply["data"]


def test_issue_uuid_identifier_and_relations(target):
    client, key = target
    issue = data(
        client(
            "query($id:String!){ issue(id:$id){ id identifier title description url team { id key name } state { id name type } assignee { id name } creator { id name } project { id name } labels { nodes { id name } } comments(first:5) { nodes { id body createdAt user { id name } } } } }",
            {"id": key},
        )
    )["issue"]
    assert issue["id"] and issue["identifier"] and isinstance(issue["title"], str)
    assert issue["team"]["key"] and issue["state"]["name"] and issue["url"]
    for key in (issue["id"], issue["identifier"]):
        assert data(client("query($id:String!){ issue(id:$id){ id } }", {"id": key}))["issue"]["id"] == issue["id"]
    assert isinstance(issue["comments"]["nodes"], list)


def test_filter_by_team_number_and_title(target):
    client, key = target
    issue = data(client("query($id:String!){ issue(id:$id){ id title number team { id key } } }", {"id": key}))["issue"]
    query = "query($filter:IssueFilter!){ issues(filter:$filter,first:5){ nodes { id } } }"
    for filters in ({"team": {"id": {"eq": issue["team"]["id"]}}, "number": {"eq": issue["number"]}}, {"title": {"eq": issue["title"]}, "team": {"key": {"eq": issue["team"]["key"]}}}):
        assert issue["id"] in {node["id"] for node in data(client(query, {"filter": filters}))["issues"]["nodes"]}


def test_page_through_a_filtered_issue_connection(target):
    client, key = target
    issue = data(client("query($id:String!){ issue(id:$id){ id team { id } } }", {"id": key}))["issue"]
    query = "query($filter:IssueFilter!,$after:String){ issues(filter:$filter,first:1,after:$after){ nodes { id } pageInfo { hasNextPage hasPreviousPage startCursor endCursor } } }"
    filters = {"team": {"id": {"eq": issue["team"]["id"]}}}
    first = data(client(query, {"filter": filters}))["issues"]
    assert len(first["nodes"]) == 1 and first["pageInfo"]["endCursor"]
    if first["pageInfo"]["hasNextPage"]:
        second = data(client(query, {"filter": filters, "after": first["pageInfo"]["endCursor"]}))["issues"]
        assert second["nodes"] and second["nodes"][0]["id"] != first["nodes"][0]["id"]


def test_team_states_and_viewer(target):
    client, key = target
    issue = data(client("query($id:String!){ issue(id:$id){ team { id } state { id } } }", {"id": key}))["issue"]
    reply = data(client("query($id:String!){ team(id:$id){ id name key states { nodes { id name type } } } teams(first:5){ nodes { id key } } viewer { id name } }", {"id": issue["team"]["id"]}))
    assert issue["state"]["id"] in {state["id"] for state in reply["team"]["states"]["nodes"]}
    assert reply["viewer"]["id"] and reply["teams"]["nodes"]


def test_missing_issue_is_a_graphql_error(target):
    client, _ = target
    reply = client('query { issue(id:"00000000-0000-4000-8000-000000000000"){ id } }')
    assert reply["errors"] and reply["data"] is None
    assert reply["errors"][0]["extensions"]["code"] == "INPUT_ERROR"
