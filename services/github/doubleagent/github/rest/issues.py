"""Issues, their timeline, assignees and locks."""

from __future__ import annotations

from doubleagent.github.rest.common import (
    _belongs,
    _change_people,
    _effect,
    _html,
    _issue,
    _list,
    _new,
    _newest_first,
    _one,
    _people,
    _required,
    _url,
    public,
)
from doubleagent.github.rest.labels import _label, _label_names
from doubleagent.github.rest.milestones import _milestone_ref
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Reply

# What an issue-shaped view of a pull request leaves out (issue lists and search results).
_PULL_ONLY = {
    "auto_merge",
    "head",
    "base",
    "merged",
    "mergeable",
    "mergeable_state",
    "merged_by",
    "merge_commit_sha",
    "maintainer_can_modify",
    "changed_files",
    "additions",
    "deletions",
    "review_comments",
    "commits",
    "requested_reviewers",
    "diff_url",
    "patch_url",
    "issue_url",
    "rebaseable",
    "review_comment_url",
    "commits_url",
    "statuses_url",
}


def issue_view(run, full_name, item):
    """An issue as the issues list and search show it; a pull request gets a pull_request key and no pull-only fields."""
    number = item["number"]
    pull = "head" in item and "base" in item
    view = {key: value for key, value in item.items() if key not in _PULL_ONLY}
    assignees = item.get("assignees") or []
    view.update(
        url=_url(run, full_name, f"/issues/{number}"),
        repository_url=_url(run, full_name),
        html_url=item.get("html_url") or _html(run, full_name, f"/{'pull' if pull else 'issues'}/{number}"),
        comments_url=_url(run, full_name, f"/issues/{number}/comments"),
        locked=item.get("locked", False),
        closed_at=item.get("closed_at"),
        state_reason=item.get("state_reason"),
        author_association=item.get("author_association", "CONTRIBUTOR"),
        assignee=assignees[0] if assignees else None,
        comments=item["comments"] if isinstance(item.get("comments"), int) else sum(_belongs(c, "issue_number", number) for c in run.repo(full_name).get("comments", [])),
    )
    if pull:
        view["pull_request"] = {
            "url": _url(run, full_name, f"/pulls/{number}"),
            "html_url": _html(run, full_name, f"/pull/{number}"),
            "diff_url": _html(run, full_name, f"/pull/{number}.diff"),
            "patch_url": _html(run, full_name, f"/pull/{number}.patch"),
            "merged_at": item.get("merged_at"),
        }
    return view


@repo_route("GET", "/issues")
def list_issues(ctx):
    """List issues and pull requests, as GitHub does (state filter, pagination)."""
    items = list(ctx.repo.get("issues", {}).values()) + list(ctx.repo.get("pulls", {}).values())
    state = _one(ctx.query, "state", "open")
    if state != "all":
        items = [item for item in items if item.get("state") == state]
    items = _newest_first(_filter_issues(items, ctx.query), ctx.query)
    return _list([issue_view(ctx.run, ctx.full_name, item) for item in items], ctx.query, ctx.run.base_url, ctx.path)


def _filter_issues(items, query):
    """The issues list filters: labels, assignee, creator, mentioned, milestone and since."""
    labels = [name for name in str(_one(query, "labels", "") or "").split(",") if name]
    if labels:
        items = [item for item in items if {name.lower() for name in labels} <= {label["name"].lower() for label in item.get("labels", [])}]
    assignee = _one(query, "assignee")
    if assignee:
        logins = lambda item: {person["login"] for person in item.get("assignees", [])}
        items = [item for item in items if (bool(logins(item)) if assignee == "*" else not logins(item) if assignee == "none" else assignee in logins(item))]
    if _one(query, "creator"):
        items = [item for item in items if item.get("user", {}).get("login") == _one(query, "creator")]
    if _one(query, "mentioned"):
        items = [item for item in items if "@" + _one(query, "mentioned") in (item.get("body") or "")]
    milestone = _one(query, "milestone")
    if milestone:
        number = lambda item: (item.get("milestone") or {}).get("number")
        items = [item for item in items if (number(item) is not None if milestone == "*" else number(item) is None if milestone == "none" else str(number(item)) == str(milestone))]
    if _one(query, "since"):
        items = [item for item in items if (item.get("updated_at") or "") >= _one(query, "since")]
    return items


@repo_route("GET", "/issues/{number:int}")
def get_issue(ctx, number):
    """An issue (or a pull request, by its number)."""
    return Reply(200, public(_issue(ctx.repo, number)))


@repo_route("PATCH", "/issues/{number:int}")
def update_issue(ctx, number):
    """Update an issue's title, body, state or state reason."""
    body = ctx.body
    issue = _issue(ctx.repo, number)
    if "state" in body and body["state"] not in ("open", "closed"):
        raise BadRequest("Validation Failed: invalid state")
    if "title" in body and (not isinstance(body["title"], str) or not body["title"].strip()):
        raise BadRequest("Validation Failed: title is required")
    now = ctx.run.world["now"]
    if "milestone" in body:
        issue["milestone"] = _milestone_ref(ctx.repo, body["milestone"])
    people = _people(ctx.run, body["assignees"]) if "assignees" in body else None
    labels = [_label(ctx.run, ctx.repo, name) for name in _label_names({"labels": body["labels"]})] if "labels" in body else None
    issue.update({key: body[key] for key in ("title", "body", "state", "state_reason") if key in body}, updated_at=now)
    if people is not None:
        issue["assignees"] = people
    if labels is not None:
        issue["labels"] = labels
    if "state" in body:
        issue["closed_at"] = now if body["state"] == "closed" else None
        if "state_reason" not in body:
            issue["state_reason"] = "reopened" if body["state"] == "open" else "completed"
    _effect(ctx.run, "update_issue", issue)
    return Reply(200, public(issue))


@repo_route("POST", "/issues")
def create_issue(ctx):
    """Create an issue (title, body, labels; assignees are recorded by login)."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "title")
    if not isinstance(body["title"], str) or not body["title"].strip():
        raise BadRequest("Validation Failed: title is required")
    number = max([0, *map(int, repo.get("pulls", {})), *map(int, repo.get("issues", {}))]) + 1
    labels = [_label(run, repo, name) for name in _label_names({"labels": body.get("labels", [])})]
    assignees = _people(run, body.get("assignees", []))
    issue = _new(
        run,
        "I",
        number=number,
        title=body["title"],
        body=body.get("body") or "",
        state="open",
        labels=labels,
        assignees=assignees,
        comments=0,
        closed_at=None,
        author_association="CONTRIBUTOR",
        locked=False,
        milestone=_milestone_ref(repo, body.get("milestone")),
        state_reason=None,
    )
    issue.update(
        url=_url(run, full_name, f"/issues/{number}"),
        html_url=_html(run, full_name, f"/issues/{number}"),
        repository_url=_url(run, full_name),
        comments_url=_url(run, full_name, f"/issues/{number}/comments"),
    )
    repo.setdefault("issues", {})[str(number)] = issue
    _effect(run, "create_issue", issue)
    return Reply(201, public(issue))


@repo_route("GET", "/issues/{number:int}/timeline")
def get_issue_timeline(ctx, number):
    """Timeline of an issue or pull request, built from its comments, reviews and review comments."""
    repo = ctx.repo
    _issue(repo, number)
    events = [{**c, "event": "commented"} for c in repo.get("comments", []) if _belongs(c, "issue_number", number)]
    events += [{**r, "event": "reviewed"} for r in repo.get("reviews", []) if _belongs(r, "pull_number", number)]
    events += [{**c, "event": "line-commented"} for c in repo.get("review_comments", []) if _belongs(c, "pull_number", number)]
    events.sort(key=lambda event: (event.get("created_at") or event.get("submitted_at") or "", event.get("id", 0)))
    return _list(events, ctx.query, ctx.run.base_url, ctx.path)


@repo_route("POST", "/issues/{number:int}/assignees", add=True)
@repo_route("DELETE", "/issues/{number:int}/assignees", add=False)
def change_assignees(ctx, number, add):
    """Add or remove assignees (logins) on an issue or pull request."""
    issue = _issue(ctx.repo, number)
    _change_people(ctx, issue, "assignees", ctx.body.get("assignees", []), add)
    _effect(ctx.run, "add_assignees" if add else "remove_assignees", issue)
    return Reply(201 if add else 200, public(issue))


@repo_route("PUT", "/issues/{number:int}/lock", lock=True)
@repo_route("DELETE", "/issues/{number:int}/lock", lock=False)
def lock_issue(ctx, number, lock):
    """Lock or unlock the conversation of an issue or pull request."""
    issue = _issue(ctx.repo, number)
    issue["locked"] = lock
    issue["active_lock_reason"] = ctx.body.get("lock_reason") if lock else None
    issue["updated_at"] = ctx.run.world["now"]
    _effect(ctx.run, "lock_issue" if lock else "unlock_issue", issue)
    return Reply(204)
