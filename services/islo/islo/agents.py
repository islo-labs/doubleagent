"""Factory Agents: `GET /factories/{factory}/agents` and `GET /factories/{factory}/agents/{name}`, which `islo agent list|get` call.

web-api at the ref `delegator-eval/WEB_API_REF` pins (`src/agents/router.py`, `services/api.py` `list_agents_page`): the query is checked first
(`limit` 1 to 200, `type` one of the three kinds, 422), then the factory (404), then `sort` (only `created_at`, 400), then the cursor (400).
Rows are newest first by `created_at`, then id, and a page is `{items, next_cursor}` with no total. The item keys are the recorded `agent-list`
skeleton, cut to the keys web-api's response model gives the agent's `type` (a script agent has `commands`, a prompt agent has no `commands`).

A world with no `agents` key does not model agents, so both routes are a gap there, never an empty list.
"""

from __future__ import annotations

from doubleagent_sdk import Gap, Reply, Request

from islo import views
from islo.errors import IsloError, not_found
from islo.router import decode_cursor, encode_cursor, route
from islo.router import limit as page_limit
from islo.routes import factory_of
from islo.run import IsloRun

TYPES = ("prompt", "script", "decision")
SORT_FIELDS = ["created_at"]
BASE = ("id", "name", "description", "icon", "color", "type", "machine")
KEYS = {
    "prompt": BASE + ("harness", "model", "model_provider", "prompt", "effort", "knowledge", "skills", "mcp"),
    "script": BASE + ("commands",),
    "decision": BASE + ("model", "questions"),
}


def agents_of(state: IsloRun, factory: dict) -> list[dict]:
    if "agents" not in state.world:
        raise Gap("the world has no agents")
    return [agent for agent in state.world["agents"] if agent.get("factory_id") == factory["id"]]


NULLABLE = ("effort", "model_provider")  # optional in web-api's `PromptAgentResponse`, null when unset (the CLI then leaves them out)


def agent_view(agent: dict) -> dict:
    """The agent as web-api sends it: the recorded keys its type has, with typed defaults for the ones the world leaves out (null where web-api's is)."""
    shape = views.shapes()["agent-list"][0]
    full = views.project({**dict.fromkeys(NULLABLE), **agent}, shape)
    return {key: full[key] for key in KEYS[agent["type"]] if key in full}


@route("GET", "/factories/{factory}/agents")
def list_agents(state: IsloRun, request: Request, args: dict) -> Reply:
    """The Agents of one factory, newest first, as a `{items, next_cursor}` page (`limit`, `cursor`, `sort`, `type`)."""
    query = request.query
    limit = page_limit(query, 50, 200)
    kind = query.get("type", [None])[0]
    if kind is not None and kind not in TYPES:
        raise IsloError("VALIDATION_ERROR", hint="query.type: Input should be 'prompt', 'script' or 'decision'")
    factory = factory_of(state, args["factory"])
    sort = query.get("sort", [None])[0] or "-created_at"
    field = sort.lstrip("-")
    if field not in SORT_FIELDS:
        raise IsloError("INVALID_INPUT", hint=f"Invalid sort field: {field!r}. Allowed: {SORT_FIELDS}")
    offset = decode_cursor(query["cursor"][0], "o", s=sort) if query.get("cursor") else 0
    found = [a for a in agents_of(state, factory) if kind is None or a.get("type") == kind]
    descending = sort.startswith("-")
    found.sort(key=lambda a: (str(a.get("created_at") or ""), a["id"]), reverse=descending)
    page = found[offset : offset + limit]
    more = offset + limit < len(found)
    return Reply(200, {"items": [agent_view(a) for a in page], "next_cursor": encode_cursor(o=offset + limit, s=sort) if more else None})


@route("GET", "/factories/{factory}/agents/{name}")
def get_agent(state: IsloRun, request: Request, args: dict) -> Reply:
    """One Agent by name. An id in the name's place is a 404, as it is live."""
    factory = factory_of(state, args["factory"])
    agent = next((a for a in agents_of(state, factory) if a["name"] == args["name"]), None)
    if not agent:
        raise not_found()
    return Reply(200, agent_view(agent))
