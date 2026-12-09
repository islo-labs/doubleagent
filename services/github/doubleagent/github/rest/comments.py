"""Issue and pull request conversation comments."""

from __future__ import annotations

from doubleagent.github.rest.common import (
    _belongs,
    _effect,
    _find,
    _html,
    _issue,
    _list,
    _new,
    _required,
    _url,
    public,
)
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Reply


def _comment(run, repo, full_name, number, body):
    subject = _issue(repo, number)
    _required(body, "body")
    if not isinstance(body["body"], str):
        raise BadRequest("Validation Failed: body must be a string")
    comment = _new(run, "IC", body=body["body"], issue_number=int(number), author_association="CONTRIBUTOR", reactions={"total_count": 0})
    page = "pull" if str(number) in repo.get("pulls", {}) else "issues"
    comment.update(
        url=_url(run, full_name, f"/issues/comments/{comment['id']}"),
        html_url=_html(run, full_name, f"/{page}/{number}#issuecomment-{comment['id']}"),
        issue_url=_url(run, full_name, f"/issues/{number}"),
    )
    count = subject.get("comments", sum(_belongs(c, "issue_number", number) for c in repo.get("comments", [])))
    repo.setdefault("comments", []).append(comment)
    subject["comments"] = count + 1
    _effect(run, "create_comment", comment)
    return comment


@repo_route("GET", "/issues/{number:int}/comments")
def list_issue_comments(ctx, number):
    """Comments on an issue or pull request conversation."""
    _issue(ctx.repo, number)
    return _list([c for c in ctx.repo.get("comments", []) if _belongs(c, "issue_number", number)], ctx.query, ctx.run.base_url, ctx.path)


@repo_route("POST", "/issues/{number:int}/comments")
def create_issue_comment(ctx, number):
    """Comment on an issue or pull request conversation."""
    _issue(ctx.repo, number)
    return Reply(201, public(_comment(ctx.run, ctx.repo, ctx.full_name, number, ctx.body)))


def _comment_collection(repo, kind):
    return repo.get("comments" if kind == "issues" else "review_comments", [])


@repo_route("GET", "/issues/comments/{comment_id:int}", kind="issues")
@repo_route("GET", "/pulls/comments/{comment_id:int}", kind="pulls")
def get_comment(ctx, comment_id, kind):
    """One issue comment (/issues/comments) or review comment (/pulls/comments)."""
    return Reply(200, public(_find(_comment_collection(ctx.repo, kind), comment_id)))


@repo_route("PATCH", "/issues/comments/{comment_id:int}", kind="issues")
@repo_route("PATCH", "/pulls/comments/{comment_id:int}", kind="pulls")
def update_comment(ctx, comment_id, kind):
    """Edit the body of an issue comment or a review comment."""
    comment = _find(_comment_collection(ctx.repo, kind), comment_id)
    _required(ctx.body, "body")
    comment.update(body=ctx.body["body"], updated_at=ctx.run.world["now"])
    _effect(ctx.run, "update_comment", comment)
    return Reply(200, public(comment))


@repo_route("DELETE", "/issues/comments/{comment_id:int}", kind="issues")
@repo_route("DELETE", "/pulls/comments/{comment_id:int}", kind="pulls")
def delete_comment(ctx, comment_id, kind):
    """Delete an issue comment or a review comment."""
    collection = _comment_collection(ctx.repo, kind)
    comment = _find(collection, comment_id)
    collection.remove(comment)
    _effect(ctx.run, "delete_comment", comment)
    return Reply(204)


@repo_route("GET", "/issues/comments", kind="issues")
@repo_route("GET", "/pulls/comments", kind="pulls")
def list_comments(ctx, kind):
    """All issue comments (/issues/comments) or review comments (/pulls/comments) in the repo."""
    return _list(_comment_collection(ctx.repo, kind), ctx.query, ctx.run.base_url, ctx.path)
