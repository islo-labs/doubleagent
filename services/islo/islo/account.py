"""What `islo status` reads: integrations, the plan, compute regions, and the sandbox list.

The tenant is a fixed invented one. Only the sandbox list comes from the world (`sandboxes`, empty when it has none).
Compute URLs stay canonical for gateway routing; local responses adapt them to the explicit base URL.
"""

from __future__ import annotations

from doubleagent_sdk import Reply, Request

from islo import views
from islo.auth import TENANT
from islo.errors import IsloError
from islo.router import number, route
from islo.run import IsloRun

UPSTREAM = "https://api.islo.dev"
UPSTREAM_WS = "wss://api.islo.dev"
INTEGRATIONS = (
    {"provider": "github", "connected": True, "level": "tenant", "connected_at": "2026-01-01T00:00:00Z", "username": "acme-evals-bot", "scopes": ["repo", "read:org"]},
    {"provider": "linear", "connected": False},
    {"provider": "slack", "connected": False},
)
SANDBOX_SHAPE = {
    "id": "str",
    "name": "str",
    "status": "str",
    "image": "str",
    "network": "str|null",
    "spec": {"vcpus": "int|null", "memory_mb": "int|null", "disk_gb": "int|null"},
    "workdir": "str|null",
    "created_at": "str|null",
    "created_by": "str|null",
    "created_by_entity": "str|null",
    "lifecycle": "any",
}


@route("GET", "/integrations")
def list_integrations(state: IsloRun, request: Request, args: dict) -> Reply:
    """The tenant's integrations: GitHub connected, the rest not."""
    return Reply(200, {"integrations": [dict(item) for item in INTEGRATIONS]})


@route("GET", "/tenants/subscription")
def get_subscription(state: IsloRun, request: Request, args: dict) -> Reply:
    """The tenant's plan."""
    return Reply(200, {"plan": TENANT["plan"], "status": "active"})


@route("GET", "/tenants/regions")
def list_regions(state: IsloRun, request: Request, args: dict) -> Reply:
    """One compute region, with canonical URLs adapted by the response hook for local clients."""
    return Reply(200, {"regions": [{"key": "default", "label": "Default", "api_url": UPSTREAM, "ws_url": UPSTREAM_WS, "is_default": True}]})


def sandbox_view(state: IsloRun, sandbox: dict) -> dict:
    view = {
        "id": state.uid("sandbox", sandbox["name"]),
        "status": "running",
        "image": "islo-runner:latest",
        "network": None,
        "workdir": None,
        "created_at": state.world["now"],
        "created_by": None,
        "created_by_entity": None,
        "lifecycle": None,
        **sandbox,
        "spec": {"vcpus": 2, "memory_mb": 2048, "disk_gb": 10, **(sandbox.get("spec") or {})},
    }
    return views.project(view, SANDBOX_SHAPE)


def sandbox_of(state: IsloRun, name: str) -> dict:
    sandbox = next((s for s in state.world["sandboxes"] if s["name"] == name), None)
    if not sandbox:
        raise IsloError("SANDBOX_NOT_FOUND", f"Sandbox '{name}' not found")
    return sandbox


@route("GET", "/sandboxes")
def list_sandboxes(state: IsloRun, request: Request, args: dict) -> Reply:
    """The world's sandboxes as a page, filtered by `status`. `created_by=me` is every one of them."""
    found = [sandbox_view(state, s) for s in state.world["sandboxes"]]
    if request.query.get("status"):
        found = [s for s in found if s["status"] in request.query["status"]]
    offset, limit = number(request.query, "offset", 0), number(request.query, "limit", 100)
    return Reply(200, {"items": found[offset : offset + limit], "total": len(found), "limit": limit, "offset": offset})


@route("GET", "/sandboxes/{name}")
def get_sandbox(state: IsloRun, request: Request, args: dict) -> Reply:
    """One sandbox of the world."""
    return Reply(200, sandbox_view(state, sandbox_of(state, args["name"])))


@route("GET", "/sandboxes/{name}/shares")
def list_shares(state: IsloRun, request: Request, args: dict) -> Reply:
    """The sandbox's shared ports, as a bare array (none unless the world gives `shares`)."""
    return Reply(200, sandbox_of(state, args["name"]).get("shares", []))
