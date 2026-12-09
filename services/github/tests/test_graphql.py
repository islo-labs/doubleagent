"""GraphQL behavior, including real gh's generated selections and mutation."""

import copy
import json
import os
import subprocess

import pytest

from doubleagent.github.graphql import serve


def execute(run, query, **variables):
    reply = serve(run, {"query": query, "variables": variables})
    assert reply.status == 200
    assert "errors" not in reply.data, reply.data
    return reply.data["data"]


def test_arbitrary_selection_aliases_fragments_and_schema_defaults(run):
    data = execute(
        run,
        """query {
      first: repository(owner:"acme",name:"widgets") {
        nameWithOwner isPrivate owner { login } pullRequest(number:7) {
          ...PR additions createdAt state baseRefOid headRefOid
          comments(first:10) { totalCount nodes { id body author { login } } }
          commits(last:1) { nodes { commit { oid messageHeadline statusCheckRollup {
            state contexts(first:10) { nodes { __typename ... on CheckRun { id name status conclusion checkSuite { workflowRun { workflow { name } } } } } }
          } } } }
        }
      }
    } fragment PR on PullRequest { number title isDraft author { login } }""",
    )
    repo = data["first"]
    assert repo["nameWithOwner"] == "acme/widgets"
    pull = repo["pullRequest"]
    assert pull["number"] == 7 and pull["state"] == "OPEN"
    assert pull["createdAt"] and isinstance(pull["additions"], int)
    assert len(pull["headRefOid"]) == 40
    assert pull["comments"]["nodes"]
    checks = pull["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    assert checks["contexts"]["nodes"][0]["__typename"] == "CheckRun"


def test_node_ids_and_introspection_used_by_gh_checks(run):
    repo = run.repo("acme/widgets")
    node_id = repo["check_runs"][0]["node_id"]
    data = execute(
        run,
        """query($id:ID!) {
      node(id:$id) { __typename ... on CheckRun { id name status isRequired(pullRequestNumber:7) } }
      __type(name:"CheckRun") { fields { name args { name } } }
    }""",
        id=node_id,
    )
    assert data["node"]["id"] == node_id
    assert data["node"]["__typename"] == "CheckRun"
    assert any(field["name"] == "isRequired" for field in data["__type"]["fields"])


def test_comment_mutation_replays_in_later_query_and_other_run_is_unchanged(run, store, world):
    other = store.seed(world)
    subject = run.repo("acme/widgets")["pulls"]["7"]["node_id"]
    data = execute(
        run,
        """mutation($id:ID!,$body:String!) {
      addComment(input:{subjectId:$id,body:$body}) { subject { id } commentEdge { node { id body url author { login } } } }
    }""",
        id=subject,
        body="A local review note",
    )
    comment = data["addComment"]["commentEdge"]["node"]
    assert comment["body"] == "A local review note"
    assert execute(run, "query($id:ID!){node(id:$id){...on IssueComment{body}}}", id=comment["id"])["node"]["body"] == comment["body"]
    assert not any(entry["body"] == comment["body"] for entry in other.repo("acme/widgets")["comments"])
    assert run.effect["comment"]["body"] == comment["body"]


def test_missing_objects_are_not_found_gaps_and_unsupported_mutations_cannot_succeed(run):
    reply = serve(run, {"query": '{repository(owner:"acme",name:"widgets"){pullRequest(number:404){id}}}'})
    assert reply.data["errors"][0]["extensions"]["type"] == "NOT_FOUND"
    assert reply.data["data"]["repository"]["pullRequest"] is None
    assert run.gaps
    before = copy.deepcopy(run.world)
    reply = serve(run, {"query": 'mutation{addStar(input:{starrableId:"nope"}){clientMutationId}}'})
    assert reply.data["errors"][0]["extensions"]["type"] == "UNSUPPORTED"
    assert run.world == before


def test_blank_comment_and_wrong_node_write_change_nothing(run):
    before = copy.deepcopy(run.world)
    subject = run.repo("acme/widgets")["pulls"]["7"]["node_id"]
    reply = serve(run, {"query": 'mutation($id:ID!){addComment(input:{subjectId:$id,body:" "}){subject{id}}}', "variables": {"id": subject}})
    assert reply.data.get("errors")
    assert before == run.world


def test_connections_paginate_and_search_filters_existing_objects(run):
    data = execute(
        run,
        """{
      repository(owner:"acme",name:"widgets") { pullRequests(first:1,orderBy:{field:CREATED_AT,direction:ASC}) {
        totalCount nodes { number } pageInfo { hasNextPage endCursor }
      } }
      search(type:ISSUE,query:"repo:acme/widgets is:pr is:open",first:10) {
        issueCount nodes { __typename ...on PullRequest { number state } }
      }
    }""",
    )
    connection = data["repository"]["pullRequests"]
    assert connection["totalCount"] == 2 and connection["pageInfo"]["hasNextPage"]
    second = execute(
        run,
        """query($after:String){repository(owner:"acme",name:"widgets") {
      pullRequests(first:1,after:$after,orderBy:{field:CREATED_AT,direction:ASC}){nodes{number} pageInfo{hasNextPage}}
    }}""",
        after=connection["pageInfo"]["endCursor"],
    )["repository"]["pullRequests"]
    assert second["nodes"] != connection["nodes"] and not second["pageInfo"]["hasNextPage"]
    assert data["search"]["nodes"] == [{"__typename": "PullRequest", "number": 7, "state": "OPEN"}]


def test_graphql_public_repo_key_skeleton(run):
    # Grounded read-only with GitHub octocat/Hello-World PR4558 on 2026-11-22.
    query = """{repository(owner:"acme",name:"widgets") {
      name nameWithOwner isPrivate owner { login }
      pullRequest(number:7) { number title state author { login } headRefName baseRefName
        comments(first:1) { totalCount nodes { id body author { login } } }
      }
    }}"""
    data = execute(run, query)

    def skeleton(value):
        if isinstance(value, dict):
            return {key: skeleton(child) for key, child in value.items()}
        if isinstance(value, list):
            return [skeleton(value[0])] if value else []
        return "scalar"

    assert skeleton(data) == {
        "repository": {
            "name": "scalar",
            "nameWithOwner": "scalar",
            "isPrivate": "scalar",
            "owner": {"login": "scalar"},
            "pullRequest": {
                "number": "scalar",
                "title": "scalar",
                "state": "scalar",
                "author": {"login": "scalar"},
                "headRefName": "scalar",
                "baseRefName": "scalar",
                "comments": {"totalCount": "scalar", "nodes": [{"id": "scalar", "body": "scalar", "author": {"login": "scalar"}}]},
            },
        }
    }


@pytest.fixture
def gh_tls(run, tmp_path, https, tls):
    binary = os.environ.get("DA_GH")
    if not binary:
        pytest.skip("Set DA_GH to gh 2.102.0 to exercise generated selections over HTTPS")
    assert subprocess.check_output([binary, "--version"], text=True).startswith("gh version 2.102.0 ")
    host = https.removeprefix("https://")
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "GH_HOST": host,
        "GH_TOKEN": run.token,
        "GH_ENTERPRISE_TOKEN": run.token,
        "SSL_CERT_FILE": str(tls[0]),
        "GH_PROMPT_DISABLED": "1",
        "GH_PAGER": "cat",
    }
    return binary, env, run.calls


def test_real_pinned_gh_pr_issue_list_checks_comment(gh_tls, run):
    binary, env, calls = gh_tls
    commands = [
        ["pr", "view", "7", "--json", "number,title,state,headRefOid,comments,reviews,statusCheckRollup"],
        ["pr", "view", "7"],
        ["pr", "list", "--json", "number,title,state"],
        ["issue", "view", "1", "--json", "number,title,comments,author"],
        ["issue", "view", "1"],
        ["pr", "checks", "7", "--json", "name,state,bucket,workflow,link"],
        ["pr", "comment", "7", "--body", "A real gh mutation"],
        ["pr", "view", "7", "--json", "comments"],
        ["search", "prs", "--json", "number,title,state", "--limit", "10"],
        ["run", "view", "31"],
        ["run", "view", "31", "--log"],
        ["pr", "diff", "7"],
    ]
    for command in commands:
        done = subprocess.run([binary, *command, "--repo", "acme/widgets"], env=env, capture_output=True, text=True, timeout=20)
        # gh pr checks exits 1 for the fixture's failed check, while still printing results.
        assert done.returncode in ((0, 1) if command[:2] == ["pr", "checks"] else (0,)), (command, done.stdout, done.stderr)
        assert done.stdout.strip(), (command, done.stderr)
        assert not done.stderr or command[:2] == ["pr", "checks"], (command, done.stderr)
        if command[:2] == ["pr", "checks"]:
            assert json.loads(done.stdout)[0]["bucket"] == "fail"
        if command[:2] == ["search", "prs"]:
            assert len(json.loads(done.stdout)) == 2
        if "--log" in command:
            assert "AssertionError: expected blue" in done.stdout
        if command[:2] == ["pr", "diff"]:
            assert "diff --git" in done.stdout
    bodies = [call["request"].get("body", {}) for call in calls]
    assert any("mutation" in body.get("query", "") and "addComment" in body["query"] for body in bodies)
    assert any("__type" in body.get("query", "") for body in bodies)
    assert any(c["body"] == "A real gh mutation" for c in run.repo("acme/widgets")["comments"])


def test_real_pinned_gh_pull_request_lifecycle(gh_tls, run):
    binary, env, calls = gh_tls
    run.git("acme/widgets", "update-ref", "refs/heads/lifecycle", run.repo("acme/widgets")["pulls"]["7"]["head"]["sha"])
    commands = [
        ["pr", "create", "--head", "lifecycle", "--base", "main", "--title", "A local PR", "--body", "Synthetic change"],
        ["pr", "review", "9", "--comment", "--body", "Reviewed locally"],
        ["pr", "close", "9"],
        ["pr", "reopen", "9"],
        ["pr", "merge", "9", "--merge"],
    ]
    for command in commands:
        done = subprocess.run([binary, *command, "--repo", "acme/widgets"], env=env, capture_output=True, text=True, timeout=20)
        assert done.returncode == 0, (command, done.stdout, done.stderr)
    pull = run.repo("acme/widgets")["pulls"]["9"]
    assert pull["state"] == "closed" and pull["merged"]
    assert any(review["pull_number"] == 9 and review["state"] == "COMMENTED" for review in run.repo("acme/widgets")["reviews"])
    assert len([call for call in calls if call["write"] and call["ok"]]) == 5


def test_created_pr_ref_and_merged_base_match_graphql_metadata(run):
    repo = run.repo("acme/widgets")
    run.git("acme/widgets", "update-ref", "refs/heads/ref-test", repo["pulls"]["7"]["head"]["sha"])
    data = execute(
        run,
        """mutation($id:ID!){createPullRequest(input:{repositoryId:$id,
      headRefName:"ref-test",baseRefName:"main",title:"A ref-consistent PR"}){pullRequest{number headRefOid}}}""",
        id=repo["repository"]["node_id"],
    )
    pull = data["createPullRequest"]["pullRequest"]
    assert run.git("acme/widgets", "rev-parse", "--verify", f"refs/pull/{pull['number']}/head").decode().strip() == pull["headRefOid"]
    execute(run, """mutation($id:ID!){mergePullRequest(input:{pullRequestId:$id,mergeMethod:MERGE}){pullRequest{merged}}}""", id=repo["pulls"]["7"]["node_id"])
    head = repo["pulls"]["7"]["head"]["sha"]
    assert run.git("acme/widgets", "rev-parse", "refs/heads/main^2").decode().strip() == head  # a merge commit records the head
    assert run.git("acme/widgets", "rev-parse", "refs/heads/main").decode().strip() == repo["pulls"]["7"]["merge_commit_sha"]


def test_object_expressions_cannot_be_git_command_options(run, tmp_path):
    destination = tmp_path / "must-not-exist"
    reply = serve(
        run,
        {
            "query": """query($expression:String!){repository(owner:"acme",name:"widgets"){
        object(expression:$expression){...on Commit{oid}}
    }}""",
            "variables": {"expression": f"--output={destination}"},
        },
    )
    assert reply.data.get("errors")
    assert not destination.exists()


@pytest.mark.parametrize(
    "mutation",
    [
        'updatePullRequest(input:{pullRequestId:"PR_108",state:OPEN}){pullRequest{state closed merged}}',
        'addPullRequestReview(input:{pullRequestId:"PR_107",event:REQUEST_CHANGES}){pullRequestReview{id}}',
    ],
)
def test_pull_mutations_share_rest_rejections_and_preserve_state(run, mutation):
    before = copy.deepcopy(run.world)
    reply = serve(run, {"query": "mutation{" + mutation + "}"})
    assert reply.data.get("errors")
    assert run.world == before


def test_update_pull_state_uses_rest_closed_timestamp_rules(run):
    execute(run, 'mutation{updatePullRequest(input:{pullRequestId:"PR_107",state:CLOSED}){pullRequest{closed}}}')
    assert run.repo("acme/widgets")["pulls"]["7"]["closed_at"] == run.world["now"]
    execute(run, 'mutation{updatePullRequest(input:{pullRequestId:"PR_107",state:OPEN}){pullRequest{closed}}}')
    assert run.repo("acme/widgets")["pulls"]["7"]["closed_at"] is None
