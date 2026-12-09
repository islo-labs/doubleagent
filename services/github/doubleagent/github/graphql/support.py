"""Small helpers shared by the executor: typed wrappers, cursors and connections."""

from __future__ import annotations

import base64
import re

from graphql import GraphQLError


def _wrap(kind, obj, repo=None):
    if obj is None:
        return None
    return {**obj, "__typename": kind, "_repo": repo, "_source": obj}


def _cursor(index):
    return base64.b64encode(f"cursor:{index}".encode()).decode()


def _index(cursor):
    try:
        return int(base64.b64decode(cursor, validate=True).decode().split(":", 1)[1])
    except (ValueError, IndexError, UnicodeError):
        raise GraphQLError("Invalid pagination cursor") from None


def _connection(items, args):
    total = len(items)
    start = _index(args["after"]) + 1 if args.get("after") else 0
    end = _index(args["before"]) if args.get("before") else total
    start, end = max(0, start), min(total, end)
    if args.get("first") is not None:
        end = min(end, start + max(0, args["first"]))
    if args.get("last") is not None:
        start = max(start, end - max(0, args["last"]))
    nodes = items[start:end]
    return {
        "nodes": nodes,
        "edges": [{"node": node, "cursor": _cursor(i)} for i, node in enumerate(nodes, start)],
        "totalCount": total,
        "issueCount": total,
        "repositoryCount": total,
        "pageInfo": {"hasNextPage": end < total, "hasPreviousPage": start > 0, "startCursor": _cursor(start) if nodes else None, "endCursor": _cursor(end - 1) if nodes else None},
    }


_ABSENT = object()
# Repository feature flags: GraphQL field -> (key in the seeded REST metadata, value when the world omits it).
_REPOSITORY_FLAGS = {
    "mergeCommitAllowed": ("allow_merge_commit", True),
    "squashMergeAllowed": ("allow_squash_merge", True),
    "rebaseMergeAllowed": ("allow_rebase_merge", True),
    "deleteBranchOnMerge": ("delete_branch_on_merge", False),
    "autoMergeAllowed": ("allow_auto_merge", False),
    "hasIssuesEnabled": ("has_issues", True),
    "hasProjectsEnabled": ("has_projects", True),
    "hasWikiEnabled": ("has_wiki", False),
    "hasDiscussionsEnabled": ("has_discussions", False),
}


def _snake(value):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", value).lower()
