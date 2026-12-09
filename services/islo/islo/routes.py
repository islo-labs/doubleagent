"""The control-plane routes the Delegator's `islo` commands call: factories, lines, line runs, jobs and job runs.

List routes answer the bare JSON array web-api sends a client that names no `X-Islo-Api-Version`.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from doubleagent_sdk import Reply, Request

from islo import bodies, questions, views
from islo.errors import IsloError, conflict, not_found
from islo.router import decode_cursor, encode_cursor, number, payload, route
from islo.router import limit as page_limit
from islo.run import IsloRun
from islo.views import by_id, shaped

SORT_FIELDS = ["created_at", "started_at", "completed_at", "stopped_at", "asked_at"]


def factory_of(state: IsloRun, ref: str) -> dict:
    factory = by_id(state.world["factories"], ref)
    if not factory:
        raise not_found()
    return factory


def line_of(state: IsloRun, factory: dict, name: str) -> dict:
    line = views.find_line(state, factory, name)
    if not line:
        raise not_found()
    return line


def job_of(state: IsloRun, factory: dict, name: str) -> dict:
    job = views.find_job(state, factory, name)
    if not job:
        raise not_found()
    return job


def line_run_of(state: IsloRun, factory: dict, run_id: str) -> dict:
    run = views.find_line_run(state, factory, run_id)
    if not run:
        raise not_found()
    return run


def job_run_of(state: IsloRun, factory: dict, job: dict, run_id: str) -> dict:
    run = next((r for r in views.job_runs_of(state, factory, job["name"]) if r["id"] == run_id), None)
    if not run:
        raise not_found()
    return run


def job_run_detail(state: IsloRun, run: dict) -> dict:
    return shaped("job-status", views.job_run_view(state, run))


def paged(items: list[dict], query: dict[str, list[str]], high: int = 200, **bound: str) -> tuple[list[dict], str | None]:
    """One page and the cursor to the next. A cursor carries the `bound` fields (a sort) and is refused with others."""
    limit = page_limit(query, 50, high)
    offset = decode_cursor(query["cursor"][0], "o", **bound) if query.get("cursor") else number(query, "offset", 0)
    more = offset + limit < len(items)
    return items[offset : offset + limit], encode_cursor(o=offset + limit, **bound) if more else None


def legacy_page(items: list[dict], query: dict[str, list[str]]) -> list[dict]:
    """A bare-array list still takes `limit` (default 50) and `offset`, and drops the rest with no cursor or total."""
    limit = page_limit(query, 50, 200)
    raw = query.get("offset", ["0"])[0]
    try:
        offset = int(raw)
    except ValueError:
        raise IsloError("VALIDATION_ERROR", hint="offset must be an integer") from None
    if offset < 0:
        raise IsloError("VALIDATION_ERROR", hint="offset must be non-negative")
    return items[offset : offset + limit]


# --- factories and lines ---------------------------------------------------------------------------------------


@route("GET", "/factories")
def list_factories(state: IsloRun, request: Request, args: dict) -> Reply:
    """Every factory, as a bare array."""
    return Reply(200, [views.project(f, views.shapes()["factory-list"][0]) for f in state.world["factories"]])


@route("GET", "/factories/-/lines")
def list_tenant_lines(state: IsloRun, request: Request, args: dict) -> Reply:
    """The lines of every active factory, as a page."""
    active = {f["id"] for f in views.active_factories(state)}
    shape = views.shapes()["line-list-tenant"][0]
    lines = [views.project(views.line_view(state, line), shape) for line in state.world["lines"] if line["factory_id"] in active]
    items, cursor = paged(lines, request.query)
    return Reply(200, {"items": items, "next_cursor": cursor})


@route("GET", "/factories/-/line-runs")
def list_tenant_line_runs(state: IsloRun, request: Request, args: dict) -> Reply:
    """The line runs of every active factory (filters, sort, cursor and `include=total`)."""
    active = {f["id"] for f in views.active_factories(state)}
    return line_runs_page(state, request, [r for r in state.world["line_runs"] if r["factory_id"] in active])


@route("GET", "/factories/{factory}")
def get_factory(state: IsloRun, request: Request, args: dict) -> Reply:
    """One factory by key or id."""
    return Reply(200, shaped("factory-get", factory_of(state, args["factory"])))


@route("GET", "/factories/{factory}/lines")
def list_lines(state: IsloRun, request: Request, args: dict) -> Reply:
    """The lines of one factory, as a bare array of at most `limit` (default 50)."""
    factory = factory_of(state, args["factory"])
    shape = views.shapes()["line-list"][0]
    lines = [views.project(views.line_view(state, line), shape) for line in state.world["lines"] if line["factory_id"] == factory["id"]]
    return Reply(200, legacy_page(lines, request.query))


@route("GET", "/factories/{factory}/lines/{line}")
def get_line(state: IsloRun, request: Request, args: dict) -> Reply:
    """One line with its latest manifest."""
    factory = factory_of(state, args["factory"])
    return Reply(200, shaped("line-get", views.line_view(state, line_of(state, factory, args["line"]))))


# --- line runs -------------------------------------------------------------------------------------------------


def run_searchable(view: dict) -> list[str]:
    """What `q` searches: names, run id, trigger fields incl. origin, artifact titles, urls, refs and repository identity. Not run params."""
    fields = [view["name"], view["id"], view["line_name"], view["trigger"].get("source"), view["trigger"].get("provider"), view["trigger"].get("event_name")]
    fields += [v for v in (view["trigger"].get("payload") or {}).values() if isinstance(v, str)]
    for artifact in view["artifacts"]:
        ref = artifact.get("external_ref") or {}
        fields += [artifact.get("title"), artifact.get("url"), artifact.get("provider"), artifact.get("type")]
        fields += [str(v) for v in ref.values() if v is not None]
        if ref.get("owner") and ref.get("repo"):
            fields += [f"{ref['owner']}/{ref['repo']}", f"{ref['owner']}/{ref['repo']}#{ref.get('number')}"]
    return [str(f).lower() for f in fields if f]


def line_runs_page(state: IsloRun, request: Request, runs: list[dict]) -> Reply:
    """A page of line runs. A run with no line (a tenant agent chat) is never listed: web-api's list inner-joins the run's line."""
    query = request.query
    found = [views.run_view(state, r) for r in runs if r.get("line_name") is not None]
    if query.get("line_name"):
        found = [v for v in found if v["line_name"] == query["line_name"][0]]
    if query.get("status"):
        found = [v for v in found if v["status"] in query["status"]]
    for phrase in query.get("q", []):
        found = [v for v in found if any(phrase.lower() in field for field in run_searchable(v))]
    sort = query.get("sort", ["-created_at"])[0]
    field = sort.lstrip("-")
    if field not in SORT_FIELDS:
        raise IsloError("INVALID_INPUT", hint=f"Invalid sort field: {field!r}. Allowed: {SORT_FIELDS}")
    descending = sort.startswith("-")
    found.sort(key=lambda v: v["id"], reverse=descending)
    found.sort(key=lambda v: str(v.get(field) or ""), reverse=descending)
    found.sort(key=lambda v: v.get(field) is None)
    page, cursor = paged(found, query, s=sort)
    shape = views.shapes()["line-run-list-paged"]["items"][0]
    reply: dict[str, Any] = {"items": [views.project(v, shape) for v in page], "next_cursor": cursor}
    if "total" in query.get("include", []):
        reply["total"] = len(found)
    return Reply(200, reply)


@route("GET", "/factories/{factory}/line-runs")
def list_line_runs(state: IsloRun, request: Request, args: dict) -> Reply:
    """The line runs of one factory (filters, sort, cursor and `include=total`)."""
    factory = factory_of(state, args["factory"])
    return line_runs_page(state, request, [r for r in state.world["line_runs"] if r["factory_id"] == factory["id"]])


@route("GET", "/factories/{factory}/line-runs/{run}")
def get_line_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """One line run with its stages, artifacts and limits."""
    run = line_run_of(state, factory_of(state, args["factory"]), args["run"])
    return Reply(200, views.line_run_detail(state, run))


@route("GET", "/factories/{factory}/line-runs/{run}/events")
def list_line_run_events(state: IsloRun, request: Request, args: dict) -> Reply:
    """The run's timeline, after a sequence or cursor, filtered by `event_types`."""
    run = line_run_of(state, factory_of(state, args["factory"]), args["run"])
    query = request.query
    events = views.event_views(state, run)
    if query.get("event_types"):
        events = [e for e in events if e["event_type"] in query["event_types"]]
    after = decode_cursor(query["cursor"][0], "a") if query.get("cursor") else number(query, "after_sequence", 0)
    events = [e for e in events if e["sequence"] > after]
    limit = page_limit(query, 100, 500)
    page, more = events[:limit], len(events) > limit
    shape = views.shapes()["line-run-events"]["items"][0]
    return Reply(200, {"items": [views.project(e, shape) for e in page], "next_cursor": encode_cursor(a=page[-1]["sequence"]) if more else None})


def render_name(template: str | None, params: dict, fallback: str) -> str:
    if not template:
        return fallback
    return re.sub(r"{{\s*(\w+)\s*}}", lambda m: str(params.get(m.group(1), "")), template)


def request_uid(state: IsloRun, request: Request, kind: str, body: dict) -> str:
    """New ids are a pure function of the world, the write's position and the request."""
    return state.uid(kind, state.position, request.method, request.path, json.dumps(body, sort_keys=True))


def declared_params(state: IsloRun, factory: dict, manifest: dict) -> dict[str, bool]:
    """The run params a line takes, each as whether it is required: the first stage's own, and the job params the trigger's inputs feed."""
    stages = {s["id"]: s for s in manifest.get("stages", [])}
    first = next(iter(stages.values()), {})
    found = {name: bool(spec.get("required")) and spec.get("default") is None for name, spec in (first.get("params") or {}).items()}
    for transition in manifest.get("transitions", []):
        job = views.find_job(state, factory, stages.get(transition.get("to"), {}).get("job") or "") if transition.get("from") == "trigger" else None
        declared = views.job_view(state, job)["latest_version"]["manifest"]["job"].get("params") or {} if job else {}
        for key, binding in (transition.get("params") or {}).items():
            if isinstance(binding, dict) and binding.get("type") == "input":
                spec = declared.get(key) or {}
                found[binding.get("name", key)] = bool(spec.get("required")) and spec.get("default") is None
    return found


@route("POST", "/factories/{factory}/lines/{line}/runs")
def start_line_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """Start a run of a line. Params the line does not declare, or a required one the body lacks, are a 422 as web-api words it."""
    body = payload(state, request)
    factory = factory_of(state, args["factory"])
    line = line_of(state, factory, args["line"])
    view = views.line_view(state, line)
    stages = view["latest_version"]["manifest"].get("stages", [])
    params = body.get("params") or {}
    declared = declared_params(state, factory, view["latest_version"]["manifest"])
    unknown = [name for name in params if declared and name not in declared]
    if unknown:
        raise IsloError("VALIDATION_ERROR", hint=f"unknown run params: {', '.join(unknown)}")
    for name, required in declared.items():
        if required and name not in params:
            raise IsloError("VALIDATION_ERROR", hint=f"missing required run param: {name}")
    origin = (body.get("trigger_payload") or {}).get("origin")
    run = {
        "id": request_uid(state, request, "line-run", body),
        "factory_id": factory["id"],
        "line_name": line["name"],
        "status": "pending",
        "name": str(body.get("name") or render_name(view["latest_version"]["manifest"]["line"].get("run_name"), params, line["name"])),
        "run_params": params,
        "created_at": state.now(),
        "stages": [{"stage_name": stages[0]["id"], "status": "pending", "outcome": None}] if stages else [],
        "trigger": {"source": "manual", "provider": None, "event_name": None, "delivery_id": None, "payload": {"origin": origin} if origin else {}},
        "artifacts": [],
    }
    state.world["line_runs"].append(run)
    state.effect = {"line_run": run["id"]}
    return Reply(202, views.line_run_detail(state, run))


def add_event(state: IsloRun, run: dict, event_type: str, payload: dict, **fields: Any) -> dict:
    events = run["events"] = copy.deepcopy(run.get("events")) or views.derived_events(state, run)
    events.append({"event_type": event_type, "payload": payload, "created_at": state.now(), **fields})
    return events[-1]


CHAT_LINE = "tenant agent chat"  # the line name web-api's ask errors give a run with no line


@route("POST", "/factories/{factory}/line-runs/{run}/ask")
def ask_line_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """Send a message to a run's manager. Only a cancelled run is closed to it (409); any other status takes the message.

    web-api `ask_line_manager` (`src/factory/services/messages.py`): `ask_block` refuses only a cancelled run, and the message is a
    `user_message` event `{text, channel: "api", origin?}`. The manager turn it starts is not modelled, so the run keeps its status."""
    body = bodies.validate(payload(state, request), bodies.ASK)
    run = line_run_of(state, factory_of(state, args["factory"]), args["run"])
    if run["status"] == "cancelled":
        line = run.get("line_name") or CHAT_LINE
        raise conflict(f"Line run {run['id']} for line '{line}' is cancelled", f"Start a new run of '{line}'; do not ask this run.")
    add_event(state, run, "user_message", {"text": body["message"], "channel": "api", **({"origin": body["origin"]} if body.get("origin") else {})})
    state.effect = {"line_run": run["id"], "event": "user_message"}
    return Reply(202, views.line_run_detail(state, run))


@route("POST", "/factories/{factory}/line-runs/{run}/stop")
def stop_line_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """Stop a pending or running line run. A stopped one answers again with no new event, any other state is a 409, and `skip_current_stage` is a manager's (422)."""
    body = bodies.validate(payload(state, request), bodies.STOP)
    run = line_run_of(state, factory_of(state, args["factory"]), args["run"])
    if body.get("skip_current_stage"):
        raise IsloError("VALIDATION_ERROR", hint="Only a manager can explicitly skip the current stage")
    if run["status"] == "stopped":
        return Reply(202, views.line_run_detail(state, run))
    if run["status"] not in ("pending", "running"):
        raise conflict("Line run is not active, so there is nothing to stop", "Only a pending or running line run can be stopped.")
    add_event(state, run, "stopped", {"reason": body.get("reason")})
    run["status"] = "stopped"
    state.effect = {"line_run": run["id"], "status": "stopped"}
    return Reply(202, views.line_run_detail(state, run))


def restart(state: IsloRun, run: dict, event_type: str, stage_name: str, extra: dict) -> dict:
    """Run a stage again: the run is `running` with no error. The reply shows its stages as they were; the next read has a new `running` row and a `stage_started` event."""
    add_event(state, run, event_type, {"stage_name": stage_name, **extra})
    run.update({"status": "running", "error_message": None, "retry": None, "completed_at": None})
    reply = views.line_run_detail(state, run)
    last = next((s for s in reversed(run.get("stages", [])) if s.get("stage_name") == stage_name), {})
    row = {**last, "stage_name": stage_name, "status": "running", "outcome": None, "completed_at": None, "result_payload": None, "iteration": last.get("iteration", 1) + 1}
    run.setdefault("stages", []).append({**row, **({"job_run_id": state.uid("stage-job-run", run["id"], row["iteration"])} if "job_run_id" in last else {})})
    add_event(state, run, "stage_started", {"stage_name": stage_name, "iteration": row["iteration"], "triggered_by": "manual"})
    return reply


@route("POST", "/factories/{factory}/line-runs/{run}/steer")
def steer_line_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """Resume a stopped or failed line run at a stage, which runs again. A running run has no control window (409), and the stage must exist (422)."""
    body = bodies.validate(payload(state, request), bodies.STEER)
    factory = factory_of(state, args["factory"])
    run = line_run_of(state, factory, args["run"])
    if run["status"] in ("pending", "running"):
        raise conflict("Line run is still executing, so it has no control window to steer into", "Stop the run first, then steer it.")
    if run["status"] not in ("stopped", "failed"):
        raise conflict("Line run has no open control window for steering", "Steer applies while a run is parked or awaiting a decision. Start a new run instead.")
    if body["stage_name"] not in [s["id"] for s in views.line_view(state, line_of(state, factory, run["line_name"]))["latest_version"]["manifest"].get("stages", [])]:
        raise IsloError("VALIDATION_ERROR", hint=f"Line stage '{body['stage_name']}' not found")
    reply = restart(state, run, "steered", body["stage_name"], {"reason": body.get("reason")})
    state.effect = {"line_run": run["id"], "status": "running"}
    return Reply(202, reply)


@route("POST", "/factories/{factory}/line-runs/{run}/retry")
def retry_line_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """Retry the last failed stage of a failed run; any other run, or a failure that a newer attempt of its stage has replaced, is a 409."""
    bodies.validate(payload(state, request), bodies.RETRY)
    run = line_run_of(state, factory_of(state, args["factory"]), args["run"])
    stages = run.get("stages", [])
    latest = {s["stage_name"]: i for i, s in enumerate(stages)}
    failed = [stages[i] for i in sorted(latest.values()) if stages[i].get("status") == "failed"] if run["status"] == "failed" else []
    if not failed:
        raise conflict("Line run has no failed stage to retry", "Retry applies to a run with a failed stage. Check the run's stages, or start a new run.")
    reply = restart(state, run, "retried", failed[-1]["stage_name"], {"reason": None})
    state.effect = {"line_run": run["id"], "status": "running"}
    return Reply(202, reply)


@route("POST", "/factories/{factory}/line-runs/{run}/questions")
def ask_questions(state: IsloRun, request: Request, args: dict) -> Reply:
    """Ask the person behind a run questions. The body is checked first (422, or 400 for a string question), then the run (404).

    A caller with the CLI's credentials is then refused (403), whatever the run's state, as the real API refuses it. Kept from review and
    reached only when the world says `questions_actor: "manager"`: a `question_asked` event, and a pending or running run of a line stops
    to wait (`stopped`, "Awaiting an answer"). A run with no line (a tenant agent chat) keeps its status, skips the cancelled check, and
    refuses a `stage_name` (422 "Tenant agent chats have no stages"), as web-api's `ask_question` and `record_line_question` do."""
    body = payload(state, request)
    asked = questions.parse(body)
    run = line_run_of(state, factory_of(state, args["factory"]), args["run"])
    if state.world.get("questions_actor") != "manager":
        raise IsloError("ACCESS_DENIED", "Only the current job sandbox on this line run can ask a question", "Ask from the sandbox of a running job on this line run.")
    lined = run.get("line_name") is not None
    if lined and run["status"] == "cancelled":
        raise IsloError("INVALID_REQUEST", "Line run is cancelled")
    if not lined and asked["stage_name"] is not None:
        raise IsloError("VALIDATION_ERROR", hint="Tenant agent chats have no stages")
    actor = {"kind": "manager", "workflow_run_id": state.uid("manager-turn", run["id"])}
    content = questions.event_payload(asked, actor)
    asked_before = next((e for e in views.event_views(state, run) if e["event_type"] == "question_asked" and e["payload"] == content), None)
    event = asked_before or add_event(state, run, "question_asked", content, id=request_uid(state, request, "question", body))
    state.effect = {"line_run": run["id"], "question": event["id"], **({} if asked_before else {"event": "question_asked"})}
    if lined and run["status"] in ("pending", "running"):
        stopped = {"reason": "Awaiting an answer", "triggered_by": "manual", "manager_name": None, "manager_session_id": None, "actor": actor, "completed_at": state.now()}
        add_event(state, run, "stopped", stopped)
        run["status"] = "stopped"
        state.effect["status"] = "stopped"
    return Reply(201, questions.item(event, asked))


# --- jobs and job runs -----------------------------------------------------------------------------------------


@route("GET", "/factories/{factory}/jobs")
def list_jobs(state: IsloRun, request: Request, args: dict) -> Reply:
    """The jobs of one factory, as a bare array of at most `limit` (default 50)."""
    factory = factory_of(state, args["factory"])
    shape = views.shapes()["job-list"][0]
    jobs = [views.project(views.job_view(state, j), shape) for j in state.world["jobs"] if j["factory_id"] == factory["id"]]
    return Reply(200, legacy_page(jobs, request.query))


@route("GET", "/factories/{factory}/jobs/{job}")
def get_job(state: IsloRun, request: Request, args: dict) -> Reply:
    """One job with its latest manifest."""
    job = job_of(state, factory_of(state, args["factory"]), args["job"])
    return Reply(200, shaped("job-get", views.job_view(state, job)))


@route("GET", "/factories/{factory}/jobs/{job}/runs")
def list_job_runs(state: IsloRun, request: Request, args: dict) -> Reply:
    """The runs of one job, newest first, as a bare array of at most `limit` (default 50)."""
    factory = factory_of(state, args["factory"])
    job = job_of(state, factory, args["job"])
    shape = views.shapes()["job-runs"][0]
    runs = [views.project(views.job_run_view(state, r), shape) for r in views.job_runs_of(state, factory, job["name"])]
    return Reply(200, legacy_page(runs, request.query))


@route("GET", "/factories/{factory}/jobs/{job}/runs/{run}")
def get_job_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """One job run with its step timeline. A run `job run` started shows running once, then succeeded."""
    factory = factory_of(state, args["factory"])
    return Reply(200, job_run_detail(state, job_run_of(state, factory, job_of(state, factory, args["job"]), args["run"])))


@route("POST", "/factories/{factory}/jobs/{job}/runs")
def start_job_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """Start a run of a job; it begins running."""
    body = payload(state, request)
    factory = factory_of(state, args["factory"])
    job = job_of(state, factory, args["job"])
    run = {
        "id": request_uid(state, request, "job-run", body),
        "factory_id": factory["id"],
        "job_name": job["name"],
        "status": "running",
        "run_params": body.get("params") or {},
        "created_at": state.now(),
        "step_timeline": [],
        "settles": True,
    }
    state.world["job_runs"].append(run)
    state.effect = {"job_run": run["id"]}
    return Reply(202, job_run_detail(state, run))


@route("POST", "/factories/{factory}/jobs/{job}/runs/{run}/stop")
def stop_job_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """Cancel a pending or running job run; a finished one is a 409."""
    payload(state, request)
    factory = factory_of(state, args["factory"])
    run = job_run_of(state, factory, job_of(state, factory, args["job"]), args["run"])
    if run["status"] not in ("pending", "running"):
        raise conflict("Job run is not active, so there is nothing to stop", "Only a pending or running job run can be stopped.")
    stored = next(r for r in state.world["job_runs"] if r["id"] == run["id"])
    stored["status"] = "cancelled"
    state.effect = {"job_run": run["id"], "status": "cancelled"}
    return Reply(202, job_run_detail(state, stored))


@route("GET", "/job-runs/{run}")
def get_job_run_by_id(state: IsloRun, request: Request, args: dict) -> Reply:
    """A job run by id alone."""
    run = next((r for r in state.world["job_runs"] if r["id"] == args["run"]), None)
    if not run:
        raise not_found()
    return Reply(200, shaped("api-job-run", views.job_run_view(state, run)))


@route("GET", "/factories/{factory}/job-runs/{run}")
def get_factory_job_run(state: IsloRun, request: Request, args: dict) -> Reply:
    """A job run by id, which must belong to the factory."""
    factory = factory_of(state, args["factory"])
    run = next((r for r in state.world["job_runs"] if r["id"] == args["run"] and r["factory_id"] == factory["id"]), None)
    if not run:
        raise not_found()
    return Reply(200, shaped("api-job-run", views.job_run_view(state, run)))


@route("GET", "/compute-events/{command}")
def get_compute_event(state: IsloRun, request: Request, args: dict) -> Reply:
    """One step command's result, from the world's `command_events`."""
    event = state.world["command_events"].get(args["command"])
    if event is None:
        raise not_found()
    return Reply(200, shaped("job-event-exec", {"command_id": args["command"], **event}))
