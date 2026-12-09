"""Milestones and how issues and pull requests carry them."""

from __future__ import annotations

import copy
from datetime import datetime

from doubleagent.github.rest.common import _actor, _effect, _html, _list, _new, _one, _required, _url, public
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


def _milestone_ref(repo, value):
    """The milestone an issue carries (a copy), by number; None clears it."""
    if value in (None, ""):
        return None
    found = next((item for item in repo.get("milestones", []) if str(item["number"]) == str(value)), None)
    if found is None:
        raise BadRequest("Validation Failed: milestone does not exist")
    return copy.deepcopy(found)


def _milestone(repo, number):
    return next((item for item in repo.get("milestones", []) if str(item["number"]) == str(number)), None) or _raise_gap()


def _raise_gap():
    raise Gap()


def _valid_due(value):
    if value in (None, ""):
        return
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise BadRequest("Validation Failed: due_on invalid") from None


def _milestone_view(repo, milestone):
    members = [item for item in [*repo.get("issues", {}).values(), *repo.get("pulls", {}).values()] if (item.get("milestone") or {}).get("number") == milestone["number"]]
    return {**milestone, "open_issues": sum(item.get("state") == "open" for item in members), "closed_issues": sum(item.get("state") != "open" for item in members)}


def _carry_milestone(repo, milestone):
    """Issues carry a copy of their milestone: refresh the copies after the milestone changes."""
    for item in [*repo.get("issues", {}).values(), *repo.get("pulls", {}).values()]:
        if (item.get("milestone") or {}).get("number") == milestone["number"]:
            item["milestone"] = copy.deepcopy(milestone)


@repo_route("GET", "/milestones")
def list_milestones(ctx):
    """Milestones (state open by default, or closed or all)."""
    state = _one(ctx.query, "state", "open")
    items = [item for item in ctx.repo.get("milestones", []) if state == "all" or item.get("state") == state]
    items.sort(key=lambda item: item["number"], reverse=_one(ctx.query, "direction", "asc") == "desc")
    return _list([_milestone_view(ctx.repo, item) for item in items], ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/milestones/{number:int}")
def get_milestone(ctx, number):
    """One milestone with its open and closed issue counts."""
    return Reply(200, public(_milestone_view(ctx.repo, _milestone(ctx.repo, number))))


@repo_route("POST", "/milestones")
def create_milestone(ctx):
    """Create a milestone (title, state, description, due_on)."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "title")
    if any(item["title"].lower() == str(body["title"]).lower() for item in repo.get("milestones", [])):
        raise BadRequest("Validation Failed: milestone title already_exists")
    number = max([0, *(item["number"] for item in repo.get("milestones", []))]) + 1
    _valid_due(body.get("due_on"))
    if body.get("state", "open") not in ("open", "closed"):
        raise BadRequest("Validation Failed: state invalid")
    milestone = _new(
        run,
        "MI",
        number=number,
        title=body["title"],
        description=body.get("description"),
        state=body.get("state", "open"),
        due_on=body.get("due_on"),
        closed_at=run.world["now"] if body.get("state") == "closed" else None,
        creator=_actor(run),
    )
    milestone.pop("user")
    milestone.update(url=_url(run, full_name, f"/milestones/{number}"), html_url=_html(run, full_name, f"/milestone/{number}"), labels_url=_url(run, full_name, f"/milestones/{number}/labels"))
    repo.setdefault("milestones", []).append(milestone)
    _effect(run, "create_milestone", milestone)
    return Reply(201, public(_milestone_view(repo, milestone)))


@repo_route("PATCH", "/milestones/{number:int}")
def update_milestone(ctx, number):
    """Change a milestone's title, description, due date or state."""
    milestone = _milestone(ctx.repo, number)
    _valid_due(ctx.body.get("due_on"))
    for key in ("title", "description", "due_on", "state"):
        if key in ctx.body:
            milestone[key] = ctx.body[key]
    if "state" in ctx.body:
        milestone["closed_at"] = ctx.run.world["now"] if ctx.body["state"] == "closed" else None
    milestone["updated_at"] = ctx.run.world["now"]
    _carry_milestone(ctx.repo, milestone)
    _effect(ctx.run, "update_milestone", milestone)
    return Reply(200, public(_milestone_view(ctx.repo, milestone)))


@repo_route("DELETE", "/milestones/{number:int}")
def delete_milestone(ctx, number):
    """Delete a milestone; issues that carried it lose it."""
    milestone = _milestone(ctx.repo, number)
    ctx.repo["milestones"].remove(milestone)
    for item in [*ctx.repo.get("issues", {}).values(), *ctx.repo.get("pulls", {}).values()]:
        if (item.get("milestone") or {}).get("number") == milestone["number"]:
            item["milestone"] = None
    _effect(ctx.run, "delete_milestone", milestone)
    return Reply(204)
