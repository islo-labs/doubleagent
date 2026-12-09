"""Pull request reviews and review comments, including submit, dismiss and delete."""

from __future__ import annotations

import copy
import re

from doubleagent.github.rest.common import (
    _belongs,
    _effect,
    _find,
    _html,
    _list,
    _new,
    _pull,
    _required,
    _url,
    public,
)
from doubleagent.github.rest.refs import _git_ref
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


def _diff_hunk(run, full_name, pull, path, line, side):
    """The diff hunk that ends at a commented line, and the line's position in the file's diff."""
    try:
        text = run.git(full_name, "diff", f"{pull['base']['sha']}...{pull['head']['sha']}", "--", path).decode()
    except Gap:
        return None, None
    hunk, position, old, new = [], 0, 0, 0
    for raw in text.splitlines():
        header = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", raw)
        if header:
            position += 1 if hunk else 0
            hunk, old, new = [raw], int(header.group(1)) - 1, int(header.group(2)) - 1
            continue
        if not hunk:
            continue
        position += 1
        hunk.append(raw)
        if raw[:1] in (" ", "-"):
            old += 1
        if raw[:1] in (" ", "+"):
            new += 1
        if (old if side == "LEFT" else new) == line and raw[:1] in ((" ", "-") if side == "LEFT" else (" ", "+")):
            return "\n".join(hunk), position
    return None, None


def _review_comment(run, repo, full_name, number, spec, commit_id, review_id=None):
    _required(spec, "body", "path")
    if not ("line" in spec or "position" in spec):
        raise BadRequest("Validation Failed: line or position is required")
    comment = _new(run, "PRRC", pull_number=int(number), commit_id=commit_id, **{key: spec[key] for key in ("body", "path", "line", "position", "side", "start_line", "start_side") if key in spec})
    if review_id is not None:
        comment["pull_request_review_id"] = review_id
    comment.update(
        original_commit_id=commit_id,
        original_line=spec.get("line"),
        pull_request_url=_url(run, full_name, f"/pulls/{number}"),
        html_url=_html(run, full_name, f"/pull/{number}#discussion_r{comment['id']}"),
        url=_url(run, full_name, f"/pulls/comments/{comment['id']}"),
    )
    pull = repo.get("pulls", {}).get(str(number))
    if repo.get("git") and pull and "line" in spec:
        hunk, position = _diff_hunk(run, full_name, pull, spec["path"], spec["line"], spec.get("side", "RIGHT"))
        if hunk is None:
            raise BadRequest("Validation Failed: pull_request_review_thread.line could not be resolved: the line is not part of the diff")
        if hunk is not None:
            comment.setdefault("diff_hunk", hunk)
            comment.setdefault("position", position)
            comment.setdefault("original_position", position)
    repo.setdefault("review_comments", []).append(comment)
    return comment


@repo_route("GET", "/pulls/{number:int}/comments")
def list_pull_review_comments(ctx, number):
    """Review comments on a pull request."""
    _pull(ctx.repo, number)
    return _list([c for c in ctx.repo.get("review_comments", []) if _belongs(c, "pull_number", number)], ctx.query, ctx.run.base_url, ctx.path)


@repo_route("POST", "/pulls/{number:int}/comments")
def create_pull_review_comment(ctx, number):
    """Create a review comment on a pull request, or a reply when in_reply_to is given."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _pull(repo, number)
    if body.get("in_reply_to"):
        parent = _find(repo.get("review_comments", []), body["in_reply_to"])
        if not _belongs(parent, "pull_number", number):
            raise Gap()
        return _review_reply(run, repo, full_name, number, parent, body)
    _required(body, "body", "commit_id", "path")
    if not ("line" in body or "position" in body):
        raise BadRequest("Validation Failed: line or position is required")
    _git_ref(run, full_name, body["commit_id"])
    review = _new(
        run, "PRR", pull_number=int(number), body="", state="COMMENTED", commit_id=body["commit_id"], submitted_at=run.world["now"], author_association="CONTRIBUTOR"
    )  # GitHub wraps a lone comment in a review
    review.update(html_url=_html(run, full_name, f"/pull/{number}#pullrequestreview-{review['id']}"), pull_request_url=_url(run, full_name, f"/pulls/{number}"))
    repo.setdefault("reviews", []).append(review)
    comment = _review_comment(run, repo, full_name, number, body, body["commit_id"], review["id"])
    _effect(run, "create_review_comment", comment)
    return Reply(201, public(comment))


@repo_route("POST", "/pulls/{number:int}/comments/{comment_id:int}/replies")
def reply_to_review_comment(ctx, number, comment_id):
    """Reply to a review comment."""
    repo = ctx.repo
    _pull(repo, number)
    parent = _find(repo.get("review_comments", []), comment_id)
    if not _belongs(parent, "pull_number", number):
        raise Gap()
    return _review_reply(ctx.run, repo, ctx.full_name, number, parent, ctx.body)


@repo_route("GET", "/pulls/{number:int}/reviews")
def list_pull_reviews(ctx, number):
    """Reviews on a pull request."""
    _pull(ctx.repo, number)
    return _list([c for c in ctx.repo.get("reviews", []) if _belongs(c, "pull_number", number)], ctx.query, ctx.run.base_url, ctx.path)


@repo_route("POST", "/pulls/{number:int}/reviews")
def create_pull_review(ctx, number):
    """Submit a review (APPROVE, REQUEST_CHANGES, COMMENT or PENDING)."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    pull = _pull(repo, number)
    event = body.get("event", "PENDING")
    states = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED", "COMMENT": "COMMENTED", "PENDING": "PENDING"}
    text = body.get("body", "")
    if event not in states or not isinstance(text, str) or event in ("COMMENT", "REQUEST_CHANGES") and not text.strip():
        raise BadRequest("Validation Failed: invalid review event or missing body")
    if body.get("commit_id") and body["commit_id"] != pull["head"]["sha"]:
        raise BadRequest("Review commit must be the current pull request head")
    _own_pull_guard(run, pull, event)
    inline = body.get("comments", [])
    if not isinstance(inline, list) or not all(isinstance(item, dict) for item in inline):
        raise BadRequest("Validation Failed: comments must be a list of objects")
    review = _new(
        run,
        "PRR",
        pull_number=int(number),
        body=body.get("body", ""),
        state=states[event],
        commit_id=body.get("commit_id", pull["head"]["sha"]),
        submitted_at=None if event == "PENDING" else run.world["now"],
        author_association="CONTRIBUTOR",
    )
    review.update(html_url=_html(run, full_name, f"/pull/{number}#pullrequestreview-{review['id']}"), pull_request_url=_url(run, full_name, f"/pulls/{number}"))
    repo.setdefault("reviews", []).append(review)
    created = [_review_comment(run, repo, full_name, number, item, review["commit_id"], review["id"]) for item in inline]
    _effect(run, "create_review", review)
    if created:
        run.effect["comments"] = public(created)
    return Reply(200, public(review))


def _own_pull_guard(run, pull, event):
    """GitHub refuses approvals and change requests from the author of the pull request."""
    viewer = run.world.get("viewer", {}).get("login", "eval-bot")
    if pull.get("user", {}).get("login") == viewer and event in ("APPROVE", "REQUEST_CHANGES"):
        raise BadRequest("Unprocessable Entity: Can not " + ("approve your own pull request" if event == "APPROVE" else "request changes on your own pull request"))


def _pull_review(repo, number, review_id):
    _pull(repo, number)
    review = _find(repo.get("reviews", []), review_id)
    if not _belongs(review, "pull_number", number):
        raise Gap()
    return review


@repo_route("GET", "/pulls/{number:int}/reviews/{review_id:int}")
def get_pull_review(ctx, number, review_id):
    """One review."""
    return Reply(200, public(_pull_review(ctx.repo, number, review_id)))


@repo_route("GET", "/pulls/{number:int}/reviews/{review_id:int}/comments")
def list_review_comments(ctx, number, review_id):
    """Review comments that belong to one review."""
    review = _pull_review(ctx.repo, number, review_id)
    return _list([c for c in ctx.repo.get("review_comments", []) if c.get("pull_request_review_id") == review["id"]], ctx.query, ctx.run.base_url, ctx.path)


def _review_reply(run, repo, full_name, number, parent, body):
    _required(body, "body")
    comment = _new(
        run,
        "PRRC",
        pull_number=int(number),
        body=body["body"],
        in_reply_to_id=parent.get("in_reply_to_id", parent["id"]),
        **{
            key: copy.deepcopy(parent[key])
            for key in ("path", "diff_hunk", "commit_id", "original_commit_id", "line", "original_line", "position", "original_position", "side", "pull_request_review_id")
            if key in parent
        },
    )
    comment.update(
        url=_url(run, full_name, f"/pulls/comments/{comment['id']}"),
        html_url=_html(run, full_name, f"/pull/{number}#discussion_r{comment['id']}"),
        pull_request_url=_url(run, full_name, f"/pulls/{number}"),
    )
    repo.setdefault("review_comments", []).append(comment)
    _effect(run, "reply_review_comment", comment)
    return Reply(201, public(comment))


@repo_route("POST", "/pulls/{number:int}/reviews/{review_id:int}/events")
def submit_pull_review(ctx, number, review_id):
    """Submit a pending review (APPROVE, REQUEST_CHANGES or COMMENT)."""
    review = _pull_review(ctx.repo, number, review_id)
    if review.get("state") != "PENDING":
        raise BadRequest("Unprocessable Entity: Can not submit a review that is not pending")
    states = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED", "COMMENT": "COMMENTED"}
    event = ctx.body.get("event")
    if event not in states:
        raise BadRequest("Validation Failed: invalid review event")
    text = ctx.body.get("body", review.get("body", ""))
    if event in ("COMMENT", "REQUEST_CHANGES") and not (text or "").strip():
        raise BadRequest("Validation Failed: body is required for this event")
    _own_pull_guard(ctx.run, _pull(ctx.repo, number), event)
    review.update(state=states[event], body=text, submitted_at=ctx.run.world["now"])
    _effect(ctx.run, "submit_review", review)
    return Reply(200, public(review))


@repo_route("PUT", "/pulls/{number:int}/reviews/{review_id:int}/dismissals")
def dismiss_pull_review(ctx, number, review_id):
    """Dismiss an approving or change-requesting review with a message."""
    review = _pull_review(ctx.repo, number, review_id)
    _required(ctx.body, "message")
    if review.get("state") not in ("APPROVED", "CHANGES_REQUESTED"):
        raise BadRequest("Unprocessable Entity: Can not dismiss a review that is not approved or requesting changes")
    review["state"] = "DISMISSED"
    _effect(ctx.run, "dismiss_review", review)
    return Reply(200, public(review))


@repo_route("DELETE", "/pulls/{number:int}/reviews/{review_id:int}")
def delete_pending_review(ctx, number, review_id):
    """Delete a pending review and its comments."""
    review = _pull_review(ctx.repo, number, review_id)
    if review.get("state") != "PENDING":
        raise BadRequest("Unprocessable Entity: Can not delete a review that is not pending")
    ctx.repo["reviews"].remove(review)
    ctx.repo["review_comments"] = [item for item in ctx.repo.get("review_comments", []) if item.get("pull_request_review_id") != review["id"]]
    _effect(ctx.run, "delete_review", review)
    return Reply(200, public(review))
