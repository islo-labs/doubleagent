#!/usr/bin/env python3
"""Record public GitHub response key/type contracts without storing repository data.

Run from the repository root with authenticated gh. Only GET requests are issued.
The resulting contract is replayed against the synthetic world by test_contract.py.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

# Each projection is a client-visible contract shared by live and fake requests.
# Nullable or omitted display fields are outside these intentionally sparse contracts.
CASES = [
    ("repository", "", "", "", ["id", "node_id", "name", "full_name", "private", "default_branch", "owner.login"]),
    ("issue", "/issues/1", "/issues/{issue}", "", ["id", "node_id", "number", "title", "body", "state", "user.login", "created_at", "updated_at"]),
    ("pull", "/pulls/7", "/pulls/{pull}", "", ["id", "node_id", "number", "title", "state", "head.sha", "head.ref", "base.sha", "base.ref", "merged"]),
    ("issue_comments", "/issues/7/comments", "/issues/{pull}/comments", "[]", ["id", "node_id", "body", "user.login", "created_at", "updated_at"]),
    ("review_comments", "/pulls/7/comments", "/pulls/{pull}/comments", "[]", ["id", "node_id", "body", "path", "commit_id", "original_commit_id", "user.login"]),
    ("reviews", "/pulls/7/reviews", "/pulls/{pull}/reviews", "[]", ["id", "node_id", "body", "state", "commit_id", "user.login"]),
    ("pull_files", "/pulls/7/files", "/pulls/{pull}/files", "[]", ["sha", "filename", "status", "additions", "deletions", "changes"]),
    ("workflow_runs", "/actions/runs", "/actions/runs?per_page=1", "workflow_runs.[]", ["id", "name", "head_sha", "status", "conclusion"]),
    ("jobs", "/actions/runs/31/jobs", "/actions/runs/{run}/jobs", "jobs.[]", ["id", "name", "status", "conclusion", "steps"]),
    ("artifacts", "/actions/runs/31/artifacts", "/actions/artifacts?per_page=1", "artifacts.[]", ["id", "name", "size_in_bytes", "expired"]),
    ("contents", "/contents/README.md", "/contents/README.md", "", ["name", "path", "sha", "size", "type", "encoding", "content"]),
    ("tree", "/git/trees/{head}", "/git/trees/{sha}", "tree.[]", ["path", "mode", "type", "sha"]),
    ("commit", "/commits/{head}", "/commits/{sha}", "", ["sha", "node_id", "commit.message", "commit.tree.sha", "commit.author.name", "parents"]),
    ("compare", "/compare/{base}...{head}", "/compare/{base}...{sha}", "", ["status", "ahead_by", "behind_by", "total_commits", "commits", "files", "base_commit.sha", "merge_base_commit.sha"]),
    ("readme", "/readme", "/readme", "", ["name", "path", "sha", "size", "type", "encoding", "content"]),
    ("releases", "/releases", "/releases?per_page=1", "[]", ["id", "node_id", "tag_name", "name", "body", "draft", "prerelease"]),
]


def select(value, selector):
    for part in filter(None, selector.split(".")):
        if part == "[]":
            if not isinstance(value, list) or not value:
                raise ValueError("contract needs a populated public collection")
            value = value[0]
        else:
            value = value[part]
    return value


def skeleton(value, fields):
    result = {}
    for field in fields:
        obj = value
        for part in field.split("."):
            obj = obj[part]
        result[field] = (
            "null"
            if obj is None
            else "boolean"
            if isinstance(obj, bool)
            else "integer"
            if isinstance(obj, int)
            else "string"
            if isinstance(obj, str)
            else "array"
            if isinstance(obj, list)
            else "object"
        )
    return result


def get(endpoint):
    done = subprocess.run(["gh", "api", "--method", "GET", endpoint], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def record(repo):
    prefix = f"repos/{repo}"
    pulls = get(prefix + "/pulls?state=closed&per_page=20")
    # Find one public PR whose discussion and reviews exercise populated object shapes.
    pull = None
    for candidate in pulls:
        n = candidate["number"]
        if get(prefix + f"/pulls/{n}/comments") and get(prefix + f"/pulls/{n}/reviews") and get(prefix + f"/issues/{n}/comments"):
            pull = candidate
            break
    if pull is None:
        raise RuntimeError("no reviewed public PR with both comment types in latest 20 closed PRs")
    workflow = next((r for r in get(prefix + "/actions/runs?per_page=20")["workflow_runs"] if r.get("status") == "completed"), None)
    if workflow is None:
        raise RuntimeError("no completed workflow in latest 20 public runs")
    context = {"pull": pull["number"], "issue": pull["number"], "sha": pull["head"]["sha"], "base": pull["base"]["sha"], "run": workflow["id"]}
    contracts = []
    for name, local, remote, selector, fields in CASES:
        endpoint = prefix + remote.format(**context)
        # Pin workflow selected above so conclusions are stable and not in progress.
        if name == "workflow_runs":
            endpoint = prefix + f"/actions/runs?head_sha={workflow['head_sha']}&per_page=1"
        payload = get(endpoint)
        projected = skeleton(select(payload, selector), fields)
        contracts.append({"name": name, "remote": endpoint, "local": local, "select": selector, "fields": fields, "skeleton": projected})
    return {"source": "GitHub REST API, GET only", "repository": repo, "recorded_at": datetime.now(UTC).isoformat(), "contracts": contracts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="cli/cli")
    parser.add_argument("--out", type=Path, default=Path("doubleagent/tests/contracts/github-rest.json"))
    args = parser.parse_args()
    result = record(args.repo)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Recorded {len(result['contracts'])} public response contracts in {args.out}")


if __name__ == "__main__":
    main()
