"""Islo resources: the world's objects with their derived fields, cut to the key skeletons the real CLI prints.

A skeleton (`shapes.json`) comes from a recorded real `islo -o json` output, so key names and nesting are the real ones
whatever the world leaves out. A map under `*` is free-form and copied as given.
"""

from __future__ import annotations

import copy
import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

from islo.run import IsloRun

CLOSED = {"succeeded", "failed", "cancelled"}
TERMINAL = CLOSED | {"stopped"}
EXTERNAL_REF_KEYS = {
    "url": ("display_hint", "kind", "provider", "url"),
    "issue": ("id", "identifier", "issue_id", "kind", "provider", "team"),
    "message": ("channel", "kind", "provider", "ts"),
    "pull_request": ("id", "kind", "node_id", "number", "owner", "provider", "repo"),
    "comment": ("id", "kind", "node_id", "number", "owner", "provider", "repo"),
    "knowledge_item": ("kind", "provider", "slug"),
}
ISSUE_PROVIDER_KINDS = {"comment"}  # a Linear comment carries the issue's keys, a GitHub one the pull request's


@cache
def shapes() -> dict[str, Any]:
    return json.loads((Path(__file__).parent / "shapes.json").read_text())


def default_for(kind: str) -> Any:
    parts = kind.split("|")
    if "null" in parts or kind == "any":
        return None
    return {"str": "", "int": 0, "float": 0.0, "bool": False}.get(parts[0])


ABSENT = object()
OPAQUE = {"manifest", "limits"}  # keys the author sets or leaves out (a manifest, a run's limits): the CLI prints them as the API sent them, so they are the world's, not a skeleton's


def project(value: Any, shape: Any) -> Any:
    """`value` cut to the key skeleton `shape`. A key the world leaves out is filled with a typed default; a key it sets to null stays null."""
    if value is None:
        return None
    if isinstance(shape, dict):
        if "*" in shape:
            return copy.deepcopy(value) if isinstance(value, dict) else {}
        source = value if isinstance(value, dict) else {}
        return {key: copy.deepcopy(source[key]) if key in OPAQUE and isinstance(source.get(key), dict) else project(source.get(key, ABSENT), inner) for key, inner in shape.items()}
    if isinstance(shape, list):
        items = value if isinstance(value, list) else []
        return [project(item, shape[0]) for item in items] if shape else list(items)
    return default_for(shape) if value is ABSENT and isinstance(shape, str) else value


def shaped(name: str, value: Any) -> Any:
    return project(value, shapes()[name])


def by_id(items: list[dict], key: str) -> dict | None:
    return next((item for item in items if item.get("id") == key or item.get("key") == key), None)


def active_factories(state: IsloRun) -> list[dict]:
    return [f for f in state.world["factories"] if f.get("status", "active") == "active"]


def find_line(state: IsloRun, factory: dict, name: str) -> dict | None:
    return next((line for line in state.world["lines"] if line["factory_id"] == factory["id"] and line["name"] == name), None)


def find_job(state: IsloRun, factory: dict, name: str) -> dict | None:
    return next((job for job in state.world["jobs"] if job["factory_id"] == factory["id"] and job["name"] == name), None)


def find_line_run(state: IsloRun, factory: dict, run_id: str) -> dict | None:
    return next((run for run in state.world["line_runs"] if run["id"] == run_id and run["factory_id"] == factory["id"]), None)


def line_view(state: IsloRun, line: dict) -> dict:
    factory = by_id(state.world["factories"], line["factory_id"]) or {}
    version = copy.deepcopy(line.get("latest_version") or {})
    manifest = version.setdefault("manifest", {})
    stages = manifest.setdefault("stages", [])
    manifest.setdefault("line", {}).update({"name": line["name"], "description": line.get("description", ""), **manifest.get("line", {})})
    manifest.setdefault("trigger", {"type": line.get("trigger_type", "manual")})
    manifest.setdefault("limits", {"budget_usd": "10", "max_iterations": 10, "timeout": "1h"})
    version.setdefault("id", state.uid("line-version", line["id"]))
    version.setdefault("version_number", 1)
    version.setdefault("deployed_at", line.get("created_at"))
    version.setdefault("content_hash", hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest())
    resolved = [
        {"id": s["id"], "job": s.get("job"), "agent": s.get("agent"), "description": s.get("description", ""), "kind": "agent" if s.get("agent") else "deterministic", "params": []} for s in stages
    ]
    return {
        "factory_name": factory.get("name", ""),
        "status": "active",
        "stage_count": len(stages),
        "trigger_type": "manual",
        "latest_version_number": version["version_number"],
        "resolved_stages": resolved,
        **line,
        "latest_version": version,
    }


def artifact_view(artifact: dict) -> dict:
    ref = artifact.get("external_ref") or {}
    kind = ref.get("kind", artifact.get("type"))
    linear = kind in ISSUE_PROVIDER_KINDS and (ref.get("provider") or artifact.get("provider")) == "linear"
    keys = EXTERNAL_REF_KEYS["issue"] if linear else EXTERNAL_REF_KEYS.get(kind, tuple(ref))
    return {**artifact, "external_ref": {key: ref.get(key) for key in keys}}


def run_view(state: IsloRun, run: dict) -> dict:
    factory = by_id(state.world["factories"], run["factory_id"]) or {}
    line = next((entry for entry in state.world["lines"] if entry["factory_id"] == run["factory_id"] and entry["name"] == run["line_name"]), None)
    lv = line_view(state, line) if line else {"latest_version": {"id": "", "manifest": {}}}
    manifest = lv["latest_version"]["manifest"]
    line_stages = {s["id"]: s for s in manifest.get("stages", [])}
    created = run["created_at"]
    started = run.get("started_at", created)
    completed = run.get("completed_at") or (started if run["status"] in TERMINAL else None)
    artifacts = [artifact_view(a) for a in run.get("artifacts", [])]
    stages = []
    for index, stage in enumerate(run.get("stages", []), 1):
        spec = line_stages.get(stage["stage_name"], {})
        done = stage.get("status") in ("succeeded", "failed", "stopped", "cancelled")
        last = index == len(run["stages"])
        given = stage.get("artifacts")
        if given is not None:
            stage_artifacts = [artifact_view(a) for a in given]
        else:
            stage_artifacts = [{**a, "operation": "created", "status": "active", "metadata": {}} for a in artifacts] if last else []
        stages.append(
            {
                "stage_order": index,
                "iteration": 1,
                "job_run_id": state.uid("stage-job-run", run["id"], index),
                "started_at": started,
                "completed_at": completed if done else None,
                "artifact_count": len(stage_artifacts),
                "agent": spec.get("agent") or "",
                "kind": "agent" if spec.get("agent") else "deterministic",
                **stage,
                "artifacts": stage_artifacts,
            }
        )
    return {
        "factory_name": factory.get("name", ""),
        # web-api's `LineRunDetail`: a run with no line (a tenant agent chat) has no line version, so both are null
        "line_version_id": lv["latest_version"]["id"] if run.get("line_name") is not None else None,
        "line_version": lv["latest_version"] if run.get("line_name") is not None else None,
        "name": run["line_name"],
        "trigger": {"source": "manual", "provider": None, "event_name": None, "delivery_id": None, "payload": {}},
        "region": "us-east-1",
        "workflow_run_id": state.uid("workflow", run["id"]),
        "started_at": started,
        "completed_at": completed,
        "iteration_count": len(stages),
        "budget_used_usd": "0",
        "active_seconds": 0.0,
        "limits": manifest.get("limits", {}),
        "created_at": created,
        **run,
        "stages": stages,
        "artifacts": artifacts,
        "artifact_count": len(artifacts),
    }


def line_run_detail(state: IsloRun, run: dict) -> dict:
    return shaped("line-run-status", run_view(state, run))


def event_views(state: IsloRun, run: dict) -> list[dict]:
    """The run's timeline: events the world gives, else one derived from the run, then events its controls added."""
    events = copy.deepcopy(run.get("events")) or derived_events(state, run)
    for index, event in enumerate(events, 1):
        event.setdefault("id", state.uid("event", run["id"], index))
        event.setdefault("sequence", index)
        event.setdefault("created_at", run.get("started_at", run["created_at"]))
        event.setdefault("payload", {})
    return events


def derived_events(state: IsloRun, run: dict) -> list[dict]:
    view = run_view(state, run)
    events = [{"event_type": "run_started", "payload": {"params": run.get("run_params", {})}}]
    for stage in view["stages"]:
        events.append({"event_type": "stage_started", "payload": {"stage_name": stage["stage_name"], "iteration": 1}})
        if stage["status"] in ("succeeded", "failed"):
            events.append({"event_type": "stage_completed", "payload": {"stage_name": stage["stage_name"], "iteration": 1, "outcome": stage["status"]}})
    if run["status"] in CLOSED:
        events.append({"event_type": {"succeeded": "run_completed", "failed": "run_failed", "cancelled": "run_cancelled"}[run["status"]], "payload": {}})
    return events


def job_view(state: IsloRun, job: dict) -> dict:
    version = copy.deepcopy(job.get("latest_version") or {})
    manifest = version.setdefault("manifest", {})
    manifest.setdefault("job", {}).update({"name": job["name"], "version": "1", **manifest.get("job", {})})
    version.setdefault("id", state.uid("job-version", job["id"]))
    version.setdefault("version_number", 1)
    version.setdefault("deployed_at", job.get("created_at"))
    version.setdefault("content_hash", hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest())
    return {"latest_version_number": version["version_number"], "params": manifest["job"].get("params") or {}, **job, "latest_version": version}


def settled(state: IsloRun, run: dict) -> dict:
    """A run a `job run` started stays running until it has been fetched once, then succeeds, so `--watch` ends."""
    if run.get("settles") and run["status"] == "running" and state.reads_of(run["id"]):
        return {**run, "status": "succeeded", "completed_at": run.get("started_at", run["created_at"])}
    return run


def job_run_view(state: IsloRun, run: dict) -> dict:
    run = settled(state, run)
    job = next((entry for entry in state.world["jobs"] if entry["factory_id"] == run["factory_id"] and entry["name"] == run["job_name"]), None)
    version = job_view(state, job)["latest_version"] if job else {"id": "", "manifest": {}}
    created = run["created_at"]
    started = run.get("started_at", created)
    tasks = version["manifest"].get("run", {}).get("tasks", [{}])
    timeline = []
    for index, step in enumerate(run.get("step_timeline", []), 1):
        timeline.append(
            {
                "task_name": tasks[0].get("name", ""),
                "action": "exec",
                "status": "succeeded",
                "started_at": started,
                "completed_at": run.get("completed_at"),
                "compute_command_id": state.uid("command", run["id"], index),
                **step,
            }
        )
    return {
        "job_version_id": version["id"],
        "manifest": version["manifest"],
        "region": "us-east-1",
        "started_at": started,
        "completed_at": run.get("completed_at") or (started if run["status"] in CLOSED else None),
        "step_count": len(timeline),
        "run_as": {"id": state.uid("run-as"), "display_name": "eval"},
        **run,
        "step_timeline": timeline,
    }


def job_runs_of(state: IsloRun, factory: dict, name: str) -> list[dict]:
    runs = [settled(state, r) for r in state.world["job_runs"] if r["factory_id"] == factory["id"] and r["job_name"] == name]
    return sorted(runs, key=lambda r: r["created_at"], reverse=True)
