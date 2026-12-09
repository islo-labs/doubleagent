"""Repository metadata, settings, topics and people."""

from __future__ import annotations

import re

from doubleagent.github.rest.common import _effect, _list, known_users, public
from doubleagent.github.rest.refs import _existing_ref
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


@repo_route("GET", "")
def get_repository(ctx):
    """Repository metadata (open_issues_count is recomputed from the open issues and pull requests)."""
    open_items = [item for item in [*ctx.repo.get("issues", {}).values(), *ctx.repo.get("pulls", {}).values()] if item.get("state") == "open"]
    defaults = {
        "allow_squash_merge": True,
        "allow_merge_commit": True,
        "allow_rebase_merge": True,
        "allow_auto_merge": False,
        "delete_branch_on_merge": False,
        "topics": [],
        "visibility": "private" if ctx.metadata.get("private") else "public",
    }
    shown = {**defaults, **{key: value for key, value in ctx.metadata.items() if value is not None}}
    return Reply(200, public({**shown, "open_issues_count": len(open_items)}))


@repo_route("GET", "/collaborators")
def list_collaborators(ctx):
    """Users the world mentions, as collaborators (the viewer is admin)."""
    viewer = ctx.run.world.get("viewer", {}).get("login")
    items = [
        {**user, "role_name": "admin" if login == viewer else "write", "permissions": {"admin": login == viewer, "maintain": True, "push": True, "triage": True, "pull": True}}
        for login, user in known_users(ctx.run).items()
    ]
    return _list(items, ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/assignees")
def list_assignable_users(ctx):
    """Users that can be assigned: everyone the world mentions."""
    return _list(list(known_users(ctx.run).values()), ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/topics")
def list_topics(ctx):
    """Repository topics, as seeded in the repository metadata."""
    return Reply(200, {"names": ctx.metadata.get("topics", [])})


@repo_route("GET", "/contributors", needs_git=True)
def list_contributors(ctx):
    """People with commits, counted from git history and linked to users the world knows."""
    users = known_users(ctx.run)
    counts = {}
    for email in ctx.run.git(ctx.full_name, "log", "--format=%ae", "--all").decode().split():
        counts[email] = counts.get(email, 0) + 1
    items = []
    for email, count in sorted(counts.items(), key=lambda pair: -pair[1]):
        user = users.get(email.split("@")[0])
        if user:
            items.append({**user, "contributions": count})
    return _list(items, ctx.query, ctx.run.base_url, ctx.path)


_REPOSITORY_SETTINGS = (
    "description",
    "homepage",
    "has_issues",
    "has_projects",
    "has_wiki",
    "has_discussions",
    "allow_squash_merge",
    "allow_merge_commit",
    "allow_rebase_merge",
    "allow_auto_merge",
    "delete_branch_on_merge",
    "archived",
    "private",
)


@repo_route("PATCH", "")
def update_repository(ctx):
    """Edit repository settings (description, homepage, features, merge options, default_branch, visibility)."""
    metadata, body = ctx.metadata, ctx.body
    if "name" in body and body["name"] != metadata.get("name"):
        raise Gap("renaming a repository is not modelled")
    if "default_branch" in body:
        if ctx.repo.get("git") and _existing_ref(ctx.run, ctx.full_name, "refs/heads/" + body["default_branch"]) is None:
            raise BadRequest("Validation Failed: default_branch does not exist")
        metadata["default_branch"] = body["default_branch"]
        if ctx.repo.get("git"):
            ctx.run.git(ctx.full_name, "symbolic-ref", "HEAD", "refs/heads/" + body["default_branch"])
    for key in _REPOSITORY_SETTINGS:
        if key in body:
            metadata[key] = body[key]
    if "private" in body:
        metadata["visibility"] = "private" if body["private"] else "public"
    metadata["updated_at"] = ctx.run.world["now"]
    _effect(ctx.run, "update_repository", metadata)
    return get_repository(ctx)


@repo_route("PUT", "/topics")
def replace_topics(ctx):
    """Replace the repository topics (lowercase, at most 20)."""
    names = ctx.body.get("names", [])
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise BadRequest("Validation Failed: names must be a list of strings")
    names = [name.lower() for name in names]
    if len(names) > 20 or any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", name) for name in names):
        raise BadRequest("Validation Failed: invalid topic")
    ctx.metadata["topics"] = list(dict.fromkeys(names))
    _effect(ctx.run, "replace_topics", {"names": ctx.metadata["topics"]})
    return Reply(200, {"names": ctx.metadata["topics"]})
