"""Helpers shared by every REST router: paging, lookups, URLs, new objects and the call effect."""

from __future__ import annotations

import copy
from urllib.parse import urlencode

from doubleagent.store import BadRequest, Gap, Reply

INTERNAL_FIELDS = {"issue_number", "pull_number", "log", "archive", "__typename", "make_latest", "thread_resolved", "resolved_by"}


def public(value):
    if isinstance(value, dict):
        return {key: public(item) for key, item in value.items() if key not in INTERNAL_FIELDS}
    if isinstance(value, list):
        return [public(item) for item in value]
    return value


def _one(params, key, default=None):
    value = params.get(key, default)
    return value[-1] if isinstance(value, list) and value else value


def _required(body, *keys):
    for key in keys:
        if key not in body or body[key] is None or body[key] == "":
            raise BadRequest(f"Validation Failed: {key} is required")


def _find(items, ident):
    found = next((item for item in items if str(item.get("id")) == str(ident)), None)
    if found is None:
        raise Gap()
    return found


def _pull(repo, number):
    try:
        return repo.get("pulls", {})[str(number)]
    except KeyError:
        raise Gap() from None


def _issue(repo, number):
    found = repo.get("issues", {}).get(str(number)) or repo.get("pulls", {}).get(str(number))
    if found is None:
        raise Gap()
    return found


def _belongs(item, key, number):
    if key in item:
        return str(item[key]) == str(number)
    url_key = "issue_url" if key == "issue_number" else "pull_request_url"
    return str(item.get(url_key, "")).rstrip("/").endswith(f"/{number}")


def _newest_first(items, query):
    """Issue and pull request lists are newest first unless sort/direction say otherwise (number breaks ties)."""
    key = {"updated": "updated_at", "comments": "comments"}.get(str(_one(query, "sort", "created")), "created_at")

    def sort_key(item):
        value, empty = item.get(key), (0 if key == "comments" else "")
        return (value if isinstance(value, type(empty)) else empty, item.get("number", 0))

    return sorted(items, key=sort_key, reverse=_one(query, "direction", "desc") != "asc")


def _list(items, query, base_url, path):
    try:
        page = max(1, int(_one(query, "page", 1)))
        per_page = min(100, max(1, int(_one(query, "per_page", 30))))
    except (TypeError, ValueError):
        raise BadRequest("Invalid pagination") from None
    selected = items[(page - 1) * per_page : page * per_page]
    headers = {}
    if page * per_page < len(items):
        params = {**query, "page": page + 1, "per_page": per_page}
        headers["Link"] = f'<{base_url}/api/v3{path}?{urlencode(params, doseq=True)}>; rel="next"'
    return Reply(200, public(selected), headers)


def _url(run, full_name, suffix=""):
    return f"{run.base_url}/api/v3/repos/{full_name}{suffix}"


def _html(run, full_name, suffix=""):
    return f"{run.base_url}/{full_name}{suffix}"


def _actor(run):
    return copy.deepcopy(run.world.get("viewer", {"login": "eval-bot", "id": 99, "node_id": "U_99", "type": "User"}))


def _new(run, node_prefix, **fields):
    ident = run.next_id()
    now = run.world.get("now", "2026-01-02T03:04:05Z")
    return {"id": ident, "node_id": f"{node_prefix}_{ident}", "created_at": now, "updated_at": now, "user": _actor(run), **fields}


def _effect(run, operation, value):
    run.effect = {"operation": operation, "object": public(value)}


def _identity(run):
    viewer = run.world.get("viewer", {})
    login = viewer.get("login", "eval-bot")
    return viewer.get("name") or login, f"{login}@users.noreply.github.com"


def _commit_env(run, author=None):
    name, email = _identity(run)
    when = run.world["now"]
    author = author or (name, email, when)
    return {"GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1], "GIT_AUTHOR_DATE": author[2], "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": when}


def known_users(run):
    """Every user the world mentions, by login: the viewer, repository owners and anyone who authored something."""
    users = {}

    def add(user):
        if isinstance(user, dict) and user.get("login"):
            users.setdefault(user["login"], user)

    add(run.world.get("viewer"))
    for repo in run.repos.values():
        add(repo.get("repository", {}).get("owner"))
        for key in ("issues", "pulls"):
            for item in repo.get(key, {}).values():
                add(item.get("user"))
                for person in [*item.get("assignees", []), *item.get("requested_reviewers", [])]:
                    add(person)
        for key in ("comments", "reviews", "review_comments"):
            for item in repo.get(key, []):
                add(item.get("user"))
    return users


def _people(run, logins):
    if not isinstance(logins, list) or not all(isinstance(login, str) for login in logins):
        raise BadRequest("Validation Failed: expected a list of logins")
    users = known_users(run)
    missing = [login for login in logins if login not in users]
    if missing:
        raise BadRequest(f"Validation Failed: {', '.join(missing)} are not users in this world")
    return [copy.deepcopy(users[login]) for login in logins]


def _change_people(ctx, item, key, logins, add):
    people = item.setdefault(key, [])
    wanted = _people(ctx.run, logins)
    if add:
        people.extend(person for person in wanted if all(existing["login"] != person["login"] for existing in people))
    else:
        item[key] = [existing for existing in people if all(existing["login"] != person["login"] for person in wanted)]
    item["updated_at"] = ctx.run.world["now"]
