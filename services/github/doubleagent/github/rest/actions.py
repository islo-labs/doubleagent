"""GitHub Actions reads: workflow runs, jobs, artifacts and workflows."""

from __future__ import annotations

from doubleagent.github.rest.common import _find, _html, _list, _one, _url, public
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import Gap, Reply


def _artifact_view(run, full_name, artifact):
    ident = artifact["id"]
    view = {
        **artifact,
        "url": artifact.get("url") or _url(run, full_name, f"/actions/artifacts/{ident}"),
        "archive_download_url": artifact.get("archive_download_url") or _url(run, full_name, f"/actions/artifacts/{ident}/zip"),
    }
    if "archive" in artifact:
        try:
            view["size_in_bytes"] = len(run.blob(artifact["archive"]))
        except Gap:
            pass
    return view


def _workflows(run, full_name, repo):
    """Seeded workflows, or the ones the seeded workflow runs belong to."""
    if repo.get("workflows") is not None:
        return repo["workflows"]
    branch = repo.get("repository", {}).get("default_branch", "main")
    found = {}
    for item in repo.get("workflow_runs", []):
        ident = item.get("workflow_id")
        if ident is None or ident in found:
            continue
        path = item.get("path", ".github/workflows/ci.yml")
        found[ident] = {
            "id": ident,
            "node_id": f"W_{ident}",
            "name": item.get("name", "CI"),
            "path": path,
            "state": "active",
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
            "url": _url(run, full_name, f"/actions/workflows/{ident}"),
            "html_url": _html(run, full_name, f"/blob/{branch}/{path}"),
            "badge_url": _html(run, full_name, f"/workflows/{path}/badge.svg"),
        }
    return list(found.values())


def _workflow_run(repo, run_id):
    return _find(repo.get("workflow_runs", []), run_id)


@repo_route("GET", "/actions/runs")
def list_workflow_runs(ctx):
    """List workflow runs (branch, event, status and head_sha filters)."""
    runs = ctx.repo.get("workflow_runs", [])
    for field in ("branch", "event", "status", "head_sha"):
        value = _one(ctx.query, field)
        if value:
            key = "head_branch" if field == "branch" else field
            runs = [r for r in runs if r.get(key) == value or (field == "status" and r.get("conclusion") == value)]
    return Reply(200, {"total_count": len(runs), "workflow_runs": _list(runs, ctx.query, ctx.run.base_url, ctx.path).data})


@repo_route("GET", "/actions/runs/{run_id:int}")
@repo_route("GET", "/actions/runs/{run_id:int}/attempts/{attempt:int}")
def get_workflow_run(ctx, run_id, attempt=None):
    """One workflow run (an attempt number selects the same run)."""
    return Reply(200, public(_workflow_run(ctx.repo, run_id)))


@repo_route("GET", "/actions/runs/{run_id:int}/jobs", key="jobs")
@repo_route("GET", "/actions/runs/{run_id:int}/attempts/{attempt:int}/jobs", key="jobs")
@repo_route("GET", "/actions/runs/{run_id:int}/artifacts", key="artifacts")
@repo_route("GET", "/actions/runs/{run_id:int}/attempts/{attempt:int}/artifacts", key="artifacts")
def list_workflow_run_children(ctx, run_id, key, attempt=None):
    """Jobs or artifacts of one workflow run."""
    _workflow_run(ctx.repo, run_id)
    items = [item for item in ctx.repo.get(key, []) if str(item.get("run_id")) == run_id]
    if key == "artifacts":
        items = [_artifact_view(ctx.run, ctx.full_name, item) for item in items]
    return Reply(200, {"total_count": len(items), key: _list(items, ctx.query, ctx.run.base_url, ctx.path).data})


@repo_route("GET", "/actions/runs/{run_id:int}/logs")
@repo_route("GET", "/actions/runs/{run_id:int}/attempts/{attempt:int}/logs")
def get_workflow_run_logs(ctx, run_id, attempt=None):
    """The log archive of one workflow run."""
    workflow = _workflow_run(ctx.repo, run_id)
    if "log" in workflow:
        return Reply(200, ctx.run.blob(workflow["log"]), {"Content-Type": "application/zip"})
    raise Gap()


@repo_route("GET", "/actions/jobs/{job_id:int}")
def get_job(ctx, job_id):
    """One job."""
    return Reply(200, public(_find(ctx.repo.get("jobs", []), job_id)))


@repo_route("GET", "/actions/jobs/{job_id:int}/logs")
def get_job_logs(ctx, job_id):
    """The text log of one job."""
    job = _find(ctx.repo.get("jobs", []), job_id)
    if "log" not in job:
        raise Gap()
    return Reply(200, ctx.run.blob(job["log"]), {"Content-Type": "text/plain; charset=utf-8"})


@repo_route("GET", "/actions/artifacts")
def list_artifacts(ctx):
    """All artifacts in the repo."""
    items = [_artifact_view(ctx.run, ctx.full_name, item) for item in ctx.repo.get("artifacts", [])]
    return Reply(200, {"total_count": len(items), "artifacts": _list(items, ctx.query, ctx.run.base_url, ctx.path).data})


@repo_route("GET", "/actions/artifacts/{artifact_id:int}")
def get_artifact(ctx, artifact_id):
    """One artifact."""
    return Reply(200, public(_artifact_view(ctx.run, ctx.full_name, _find(ctx.repo.get("artifacts", []), artifact_id))))


@repo_route("GET", "/actions/artifacts/{artifact_id:int}/zip")
def get_artifact_archive(ctx, artifact_id):
    """The zip archive of one artifact."""
    artifact = _find(ctx.repo.get("artifacts", []), artifact_id)
    if "archive" not in artifact:
        raise Gap()
    return Reply(200, ctx.run.blob(artifact["archive"]), {"Content-Type": "application/zip"})


@repo_route("GET", "/actions/workflows")
def list_workflows(ctx):
    """All workflows in the repo."""
    workflows = _workflows(ctx.run, ctx.full_name, ctx.repo)
    return Reply(200, {"total_count": len(workflows), "workflows": public(workflows)})


def _workflow(ctx, value):
    workflow = next((w for w in _workflows(ctx.run, ctx.full_name, ctx.repo) if str(w.get("id")) == value or w.get("path") == value or str(w.get("path", "")).rsplit("/", 1)[-1] == value), None)
    if workflow is None:
        raise Gap()
    return workflow


@repo_route("GET", "/actions/workflows/{value:path}")
def get_workflow(ctx, value):
    """One workflow by id, path or file name; derived from its runs when the world lists no workflows."""
    return Reply(200, public(_workflow(ctx, value)))


@repo_route("GET", "/actions/workflows/{value:path}/runs")
def list_workflow_runs_of(ctx, value):
    """Runs of one workflow."""
    workflow = _workflow(ctx, value)
    runs = [r for r in ctx.repo.get("workflow_runs", []) if r.get("workflow_id") == workflow.get("id")]
    for field in ("branch", "event", "status", "head_sha"):
        wanted = _one(ctx.query, field)
        if wanted:
            runs = [r for r in runs if r.get(field if field != "branch" else "head_branch") == wanted or r.get("conclusion") == wanted]
    return Reply(200, {"total_count": len(runs), "workflow_runs": _list(runs, ctx.query, ctx.run.base_url, ctx.path).data})
