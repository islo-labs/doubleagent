"""Instance-level endpoints: the viewer, server metadata, rate limit, search and user profiles."""

from __future__ import annotations

from doubleagent.github import search
from doubleagent.github.rest.common import _actor, _list, _one, known_users, public
from doubleagent.github.rest.issues import issue_view
from doubleagent.github.rest.registry import route
from doubleagent.store import Gap, Reply


def _search(run, params, path):
    parsed = search.parse(str(_one(params, "q", "")), run.world.get("viewer", {}).get("login", ""))
    if parsed.unsupported:
        raise Gap("unsupported search qualifier: " + " ".join(parsed.unsupported))
    results, owners = [], {}
    for full_name, repo in run.repos.items():
        for items, kind in ((repo.get("issues", {}), "issue"), (repo.get("pulls", {}), "pr")):
            for item in items.values():
                if search.matches(parsed, full_name, kind, item):
                    results.append(item)
                    owners[id(item)] = full_name
    results = [issue_view(run, owners[id(item)], item) for item in search.order(parsed, results)]
    return Reply(200, {"total_count": len(results), "incomplete_results": False, "items": _list(results, params, run.base_url, path).data})


@route("GET", "/user")
def get_viewer(ctx):
    """The authenticated user (the world's viewer)."""
    return Reply(200, _actor(ctx.run))


@route("GET", "/meta")
def get_meta(ctx):
    """Instance metadata."""
    return Reply(200, {"installed_version": "3.20.0", "verifiable_password_authentication": False})


@route("GET", "/rate_limit")
def get_rate_limit(ctx):
    """A fixed rate limit that is never used up."""
    quota = {"limit": 5000, "used": 0, "remaining": 5000, "reset": 1893456000}
    return Reply(200, {"resources": {"core": quota, "search": quota, "graphql": quota}, "rate": quota})


@route("GET", "/search/issues")
def search_issues(ctx):
    """Search issues and pull requests (repo:, is:, state: and words)."""
    return _search(ctx.run, ctx.query, ctx.path)


@route("GET", "/users/{login}")
def get_user(ctx, login):
    """A user the world mentions (the viewer, repository owners, authors, assignees)."""
    user = known_users(ctx.run).get(login)
    if user is None:
        raise Gap()
    return Reply(200, public(user))
