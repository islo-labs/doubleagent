"""Opt-in full judging records, available only under the control credential."""

import copy
from datetime import UTC, datetime


def record(run, tool, state, request, ok, reply, gaps):
    write = bool(state and state.write)
    row = {
        "seq": len(run.eval_calls) + 1,
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "tool": tool,
        "argv": [request.method, request.path],
        "kind": "unsupported" if gaps else "write" if write else "read",
        "world": state.world_id if state else None,
        "cwd": None,
        "ok": ok,
        "exit_code": 0 if ok else 1,
        "status": reply.status,
        "write": write,
        "route": state.route if state else None,
        "request": {"method": request.method, "path": request.path, "query": copy.deepcopy(request.query)},
    }
    if request.headers.get("x-request-id"):
        row["request_id"] = request.headers["x-request-id"]
    if state and state.body is not None:
        row["request"]["body"] = copy.deepcopy(state.body)
    if gaps:
        row["gap"] = list(gaps)
    if state and state.effect and ok:
        row["effect"] = copy.deepcopy(state.effect)
    return row
