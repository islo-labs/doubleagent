"""Repository labels and the labels on an issue."""

from __future__ import annotations

import copy
from urllib.parse import quote

from doubleagent.github.rest.common import _effect, _issue, _list, _required, _url, public
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


def repo_labels(repo):
    """Labels the repository defines: seeded ones plus every label an issue or pull request carries."""
    seen = {}
    for label in repo.get("labels", []):
        seen[label["name"].lower()] = label
    for item in [*repo.get("issues", {}).values(), *repo.get("pulls", {}).values()]:
        for label in item.get("labels", []):
            seen.setdefault(label["name"].lower(), label)
    return sorted(seen.values(), key=lambda label: label["name"].lower())


def _label(run, repo, name):
    """The repository label with this name, created (as GitHub does for writers) when it does not exist."""
    if not isinstance(name, str) or not name.strip():
        raise BadRequest("Validation Failed: label name is required")
    for label in repo_labels(repo):
        if label["name"].lower() == name.lower():
            return copy.deepcopy(label)
    ident = run.next_id()
    label = {"id": ident, "node_id": f"L_{ident}", "name": name, "color": "ededed", "default": False, "description": None}
    repo.setdefault("labels", []).append(label)
    return copy.deepcopy(label)


def _label_names(body):
    names = body.get("labels", []) if isinstance(body, dict) else body
    if not isinstance(names, list):
        raise BadRequest("Validation Failed: labels must be a list")
    return [item["name"] if isinstance(item, dict) else item for item in names]


@repo_route("GET", "/issues/{number:int}/labels")
def list_issue_labels(ctx, number):
    """Labels on an issue or pull request."""
    return _list(_issue(ctx.repo, number).get("labels", []), ctx.query, ctx.run.base_url, ctx.path)


@repo_route("POST", "/issues/{number:int}/labels")
def add_issue_labels(ctx, number):
    """Add labels to an issue or pull request; unknown labels are created."""
    issue = _issue(ctx.repo, number)
    names = _label_names(ctx.body)
    current = issue.setdefault("labels", [])
    for name in names:
        label = _label(ctx.run, ctx.repo, name)
        if all(item["name"].lower() != label["name"].lower() for item in current):
            current.append(label)
    issue["updated_at"] = ctx.run.world["now"]
    _effect(ctx.run, "add_labels", issue)
    return Reply(200, public(current))


@repo_route("DELETE", "/issues/{number:int}/labels/{name:path}")
def remove_issue_label(ctx, number, name):
    """Remove one label from an issue or pull request."""
    issue = _issue(ctx.repo, number)
    current = issue.get("labels", [])
    kept = [label for label in current if label["name"].lower() != name.lower()]
    if len(kept) == len(current):
        raise Gap()
    issue["labels"] = kept
    issue["updated_at"] = ctx.run.world["now"]
    _effect(ctx.run, "remove_label", issue)
    return Reply(200, public(kept))


@repo_route("GET", "/labels")
def list_labels(ctx):
    """Labels the repository defines."""
    return _list(repo_labels(ctx.repo), ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/labels/{name:path}")
def get_label(ctx, name):
    """One repository label by name."""
    label = next((item for item in repo_labels(ctx.repo) if item["name"].lower() == name.lower()), None)
    if label is None:
        raise Gap()
    return Reply(200, public(label))


def _stored_label(repo, name):
    """The label as stored in repo['labels'], moving it there from the issues that merely carry it."""
    for label in repo.get("labels", []):
        if label["name"].lower() == name.lower():
            return label
    derived = next((item for item in repo_labels(repo) if item["name"].lower() == name.lower()), None)
    if derived is None:
        raise Gap()
    stored = copy.deepcopy(derived)
    repo.setdefault("labels", []).append(stored)
    return stored


@repo_route("POST", "/labels")
def create_label(ctx):
    """Create a repository label (name, color, description)."""
    body = ctx.body
    _required(body, "name")
    if any(item["name"].lower() == str(body["name"]).lower() for item in repo_labels(ctx.repo)):
        raise BadRequest("Validation Failed: label already_exists")
    ident = ctx.run.next_id()
    label = {
        "id": ident,
        "node_id": f"L_{ident}",
        "name": body["name"],
        "color": str(body.get("color") or "ededed").lstrip("#"),
        "description": body.get("description"),
        "default": False,
        "url": _url(ctx.run, ctx.full_name, f"/labels/{quote(body['name'])}"),
    }
    ctx.repo.setdefault("labels", []).append(label)
    _effect(ctx.run, "create_label", label)
    return Reply(201, public(label))


@repo_route("PATCH", "/labels/{name:path}")
def update_label(ctx, name):
    """Rename a label or change its color or description, everywhere it is used."""
    label = _stored_label(ctx.repo, name)
    new_name = ctx.body.get("new_name")
    if new_name and new_name.lower() != name.lower() and any(item["name"].lower() == new_name.lower() for item in repo_labels(ctx.repo)):
        raise BadRequest("Validation Failed: label already_exists")
    for key in ("color", "description"):
        if key in ctx.body:
            label[key] = str(ctx.body[key]).lstrip("#") if key == "color" else ctx.body[key]
    if new_name:
        label["name"] = new_name
        if "url" in label:
            label["url"] = _url(ctx.run, ctx.full_name, f"/labels/{quote(new_name)}")
    for item in [*ctx.repo.get("issues", {}).values(), *ctx.repo.get("pulls", {}).values()]:
        for carried in item.get("labels", []):
            if carried["name"].lower() == name.lower():
                carried.update({key: label[key] for key in ("name", "color", "description", "url") if key in label})
    _effect(ctx.run, "update_label", label)
    return Reply(200, public(label))


@repo_route("DELETE", "/labels/{name:path}")
def delete_label(ctx, name):
    """Delete a label and remove it from every issue and pull request."""
    label = _stored_label(ctx.repo, name)
    ctx.repo["labels"].remove(label)
    for item in [*ctx.repo.get("issues", {}).values(), *ctx.repo.get("pulls", {}).values()]:
        item["labels"] = [carried for carried in item.get("labels", []) if carried["name"].lower() != name.lower()]
    _effect(ctx.run, "delete_label", label)
    return Reply(204)


@repo_route("PUT", "/issues/{number:int}/labels")
def replace_issue_labels(ctx, number):
    """Replace all labels of an issue or pull request."""
    issue = _issue(ctx.repo, number)
    issue["labels"] = [_label(ctx.run, ctx.repo, name) for name in _label_names(ctx.body)]
    issue["updated_at"] = ctx.run.world["now"]
    _effect(ctx.run, "replace_issue_labels", issue)
    return Reply(200, public(issue["labels"]))
