"""Commit statuses, check runs and annotations, and the combined views of them."""

from __future__ import annotations

from doubleagent.github.rest.common import _actor, _effect, _find, _html, _list, _new, _required, _url, public
from doubleagent.github.rest.pulls import _try_auto_merge
from doubleagent.github.rest.refs import _git_ref
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


def _check_run(repo, check_run_id):
    """A check run by id; an Actions job id also names its check run, as `gh run view` assumes."""
    found = next((item for item in repo.get("check_runs", []) if str(item.get("id")) == str(check_run_id)), None)
    if found is not None:
        return found
    job = next((item for item in repo.get("jobs", []) if str(item.get("id")) == str(check_run_id)), None)
    if job is None:
        raise Gap()
    linked = str(job.get("check_run_url", "")).rstrip("/").rsplit("/", 1)[-1]
    return next(
        (item for item in repo.get("check_runs", []) if str(item.get("id")) == linked),
        {
            "id": job["id"],
            "name": job.get("name"),
            "head_sha": job.get("head_sha"),
            "status": job.get("status"),
            "conclusion": job.get("conclusion"),
            "output": {"title": job.get("name"), "summary": None, "text": None},
        },
    )


@repo_route("GET", "/check-runs/{check_run_id:int}")
def get_check_run(ctx, check_run_id):
    """One check run."""
    return Reply(200, public(_check_run(ctx.repo, check_run_id)))


@repo_route("GET", "/check-runs/{check_run_id:int}/annotations")
def list_check_run_annotations(ctx, check_run_id):
    """Annotations of one check run (seeded in output.annotations, otherwise none)."""
    check = _check_run(ctx.repo, check_run_id)
    return _list(check.get("output", {}).get("annotations", []), ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/commits/{ref:path}/check-runs", needs_git=True, kind="check-runs")
@repo_route("GET", "/commits/{ref:path}/status", needs_git=True, kind="status")
@repo_route("GET", "/commits/{ref:path}/statuses", needs_git=True, kind="statuses")
def get_commit_checks(ctx, ref, kind):
    """Check runs, combined status or commit statuses of a commit."""
    run, repo, full_name = ctx.run, ctx.repo, ctx.full_name
    sha = _git_ref(run, full_name, ref)
    checks = [c for c in repo.get("check_runs", []) if c.get("head_sha") == sha]
    if kind == "check-runs":
        return Reply(200, {"total_count": len(checks), "check_runs": public(checks)})
    statuses = [item for item in repo.get("statuses", []) if item.get("sha") == sha]
    if kind == "statuses":
        return _list(public(list(reversed(statuses))), ctx.query, run.base_url, ctx.path)
    # Check runs do not feed the legacy combined status; it is pending without commit statuses.
    latest = list({item["context"]: item for item in statuses}.values())
    states = {item["state"] for item in latest}
    state = "failure" if states & {"failure", "error"} else "pending" if not latest or "pending" in states else "success"
    return Reply(
        200,
        {
            "state": state,
            "statuses": public(latest),
            "sha": sha,
            "total_count": len(latest),
            "repository": public(ctx.metadata),
            "commit_url": _url(run, full_name, f"/commits/{sha}"),
            "url": _url(run, full_name, ctx.suffix),
        },
    )


@repo_route("POST", "/statuses/{sha:sha}", needs_git=True)
def create_status(ctx, sha):
    """Create a commit status (error, failure, pending or success) for a commit."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "state")
    if body["state"] not in ("error", "failure", "pending", "success"):
        raise BadRequest("Validation Failed: state invalid")
    try:
        _git_ref(run, full_name, sha)
    except Gap:
        raise BadRequest("No commit found for SHA: " + sha) from None
    status = _new(run, "SC", state=body["state"], description=body.get("description"), target_url=body.get("target_url"), context=body.get("context", "default"), creator=_actor(run))
    status.pop("user")
    status.update(sha=sha, url=_url(run, full_name, f"/statuses/{status['id']}"))
    repo.setdefault("statuses", []).append(status)
    _try_auto_merge(run, full_name, sha)
    _effect(run, "create_status", status)
    return Reply(201, public(status))


@repo_route("POST", "/check-runs", needs_git=True)
def create_check_run(ctx):
    """Create a check run for a commit."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "name", "head_sha")
    try:
        sha = _git_ref(run, full_name, body["head_sha"])
    except Gap:
        raise BadRequest("Validation Failed: head_sha does not exist") from None
    status = body.get("status", "completed" if body.get("conclusion") else "queued")
    if status not in ("queued", "in_progress", "completed") or status == "completed" and not body.get("conclusion"):
        raise BadRequest("Validation Failed: invalid status or conclusion")
    check = _new(
        run,
        "CR",
        name=body["name"],
        head_sha=sha,
        status=status,
        conclusion=body.get("conclusion"),
        external_id=body.get("external_id"),
        details_url=body.get("details_url"),
        started_at=body.get("started_at", run.world["now"]),
        completed_at=run.world["now"] if status == "completed" else None,
        output={"title": None, "summary": None, "text": None, "annotations_count": 0, **(body.get("output") or {})},
    )
    check.pop("user")
    check.update(
        url=_url(run, full_name, f"/check-runs/{check['id']}"), html_url=_html(run, full_name, f"/runs/{check['id']}"), app={"slug": "eval-app", "name": "Eval app"}, check_suite={"id": check["id"]}
    )
    repo.setdefault("check_runs", []).append(check)
    _try_auto_merge(run, full_name, sha)
    _effect(run, "create_check_run", check)
    return Reply(201, public(check))


@repo_route("PATCH", "/check-runs/{check_run_id:int}", needs_git=True)
def update_check_run(ctx, check_run_id):
    """Update a check run's status, conclusion or output."""
    check = _find(ctx.repo.get("check_runs", []), check_run_id)
    body = ctx.body
    for key in ("name", "details_url", "external_id", "status", "conclusion"):
        if key in body:
            check[key] = body[key]
    if "output" in body:
        check["output"] = {**check.get("output", {}), **(body["output"] or {})}
    if check.get("status") == "completed":
        if not check.get("conclusion"):
            raise BadRequest("Validation Failed: conclusion is required when completed")
        check["completed_at"] = body.get("completed_at", ctx.run.world["now"])
    _try_auto_merge(ctx.run, ctx.full_name, check["head_sha"])
    _effect(ctx.run, "update_check_run", check)
    return Reply(200, public(check))
