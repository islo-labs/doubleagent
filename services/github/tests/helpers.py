"""Helpers shared by the test modules."""

from doubleagent.github import rest
from doubleagent.github.graphql import serve as graphql

PR = '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { %s } } }'


REPO = "acme/widgets"


def call(run, path, method="GET", body=None, query=None, headers=None):
    return rest.serve(run, method, f"/repos/acme/widgets{path}", query or {}, body, headers or {})


def gql(run, query, **variables):
    reply = graphql(run, {"query": query, "variables": variables})
    assert reply.status == 200
    assert "errors" not in reply.data, reply.data
    return reply.data["data"]


def head(run, ref="main"):
    return call(run, f"/git/ref/heads/{ref}").data["object"]["sha"]


def pull_field(run, fields):
    return gql(run, PR % fields)["repository"]["pullRequest"]


def rest_graphql(run, query):
    from doubleagent.github.graphql import serve

    return serve(run, {"query": query})


def commit_edit(run, parent, path, content, message, when="2026-01-01T01:00:00Z"):
    """A commit on top of parent that replaces one top-level file."""
    entries = run.git(REPO, "ls-tree", parent).decode().splitlines()
    blob = run.git(REPO, "hash-object", "-w", "--stdin", input=content.encode()).decode().strip()
    kept = [line for line in entries if line.split("\t", 1)[1] != path]
    tree = run.git(REPO, "mktree", input=("\n".join([*kept, f"100644 blob {blob}\t{path}"]) + "\n").encode()).decode().strip()
    env = {
        "GIT_AUTHOR_NAME": "Teo",
        "GIT_AUTHOR_EMAIL": "teo@example.invalid",
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_NAME": "Teo",
        "GIT_COMMITTER_EMAIL": "teo@example.invalid",
        "GIT_COMMITTER_DATE": when,
    }
    return run.git(REPO, "commit-tree", tree, "-p", parent, "-m", message, env=env).decode().strip()
