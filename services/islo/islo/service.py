"""Islo routes on the shared SDK; gateway headers select the isolated run."""

from __future__ import annotations

import base64
import hmac

from doubleagent_sdk import BadRequest, Gap, Reply, Request, Service

from islo import account, agents, auth, routes  # noqa: F401
from islo.errors import IsloError, bad_uuid, body, request_id
from islo.router import ROUTER, json_body, match
from islo.run import COLLECTIONS, IsloRun

AUTH_TOKEN = "/auth/token"
ROUTED_HOSTS = ("api.islo.dev", "islo.fake.islo.dev")
UUID_PARAMS = {"run": "run_id", "command": "command_id"}


def credential(authorization: str) -> str:
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() in ("bearer", "token"):
        return value.strip()
    if scheme.lower() == "basic":
        try:
            return base64.b64decode(value, validate=True).decode().split(":", 1)[1]
        except (ValueError, UnicodeError, IndexError):
            pass
    return ""


def _validate(raw: dict) -> None:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not raw["id"]:
        raise BadRequest("world needs a nonempty id")
    for collection in COLLECTIONS:
        if collection in raw and (not isinstance(raw[collection], list) or not all(isinstance(x, dict) and isinstance(x.get("id", ""), str) for x in raw[collection])):
            raise BadRequest(f"{collection} must be an array of objects")
    if "command_events" in raw and not isinstance(raw["command_events"], dict):
        raise BadRequest("command_events must be an object")
    for factory in raw.get("factories", []):
        if not factory.get("id") or not factory.get("key"):
            raise BadRequest("a factory needs an id and a key")
    if "agents" in raw:
        if not isinstance(raw["agents"], list) or not all(isinstance(x, dict) for x in raw["agents"]):
            raise BadRequest("agents must be an array of objects")
        for agent in raw["agents"]:
            if not all(isinstance(agent.get(key), str) and agent[key] for key in ("id", "factory_id", "name")):
                raise BadRequest("an agent needs an id, a factory_id and a name")
            if agent.get("type") not in agents.TYPES:
                raise BadRequest("an agent's type must be prompt, script or decision")
        names = [(a["factory_id"], a["name"]) for a in raw["agents"]]
        if len(names) != len(set(names)):
            raise BadRequest("agent names must be unique within a factory")


class Islo(Service):
    name = "islo"
    headers = {"X-Islo-Api-Version": "2026-02-23"}

    def __init__(self):
        super().__init__()
        self.router = ROUTER

    def validate(self, world):
        _validate(world)

    def seed(self, run):
        run.islo = IsloRun(run)

    def handle(self, run, request):
        state = run.islo
        state.begin()
        exchange = request.method == "POST" and request.path.rstrip("/") == AUTH_TOKEN
        # The gateway header has already selected the run. Vendor auth can never
        # select or rescue another run, even when the CLI supplies a valid JWT.
        if exchange:
            try:
                token = str(json_body(request.body, request.headers.get("content-type", "")).get("access_key", ""))
            except BadRequest:
                token = ""
        else:
            token = auth.run_token(credential(request.headers.get("authorization", "")))
        routed = request.headers.get("x-original-host") in ROUTED_HOSTS
        if not routed and not hmac.compare_digest(token.encode(), run.token.encode()):
            return self.unauthorized(request)
        state.write = request.method not in ("GET", "HEAD") and not exchange
        try:
            found = match(request.method, request.path)
            if not found:
                raise Gap("route is not supported")
            entry, args = found
            state.route = entry.template
            for name, param in UUID_PARAMS.items():
                problem = bad_uuid(param, args[name]) if name in args else None
                if problem:
                    raise problem
            reply = entry.handler(state, request, args)
            reply.headers.update(self.headers)
            reply.headers["X-Request-ID"] = request_id(request.method, request.path, request.headers.get("x-request-id"))
            return reply
        finally:
            state.position += int(state.write)
            if request.method == "GET":
                key = request.path.rstrip("/").rsplit("/", 1)[-1]
                state.reads[key] += 1

    def unauthorized(self, request: Request) -> Reply:
        return self.reply(IsloError("AUTH_REQUIRED"), request)

    def error(self, exc: Gap | BadRequest, request: Request) -> Reply:
        if isinstance(exc, Gap):
            return self.reply(IsloError("RESOURCE_NOT_FOUND"), request, unrouted=True)
        if isinstance(exc, IsloError):
            return self.reply(exc, request)
        return self.reply(IsloError("VALIDATION_ERROR" if exc.status == 422 else "INVALID_INPUT", hint=str(exc)), request, exc.status)

    def reply(self, error: IsloError, request: Request, status: int | None = None, unrouted: bool = False) -> Reply:
        """An unrouted path is FastAPI's own `{"detail": "Not Found"}`, not an Islo error body."""
        sent = request_id(request.method, request.path, request.headers.get("x-request-id"))
        reply = Reply(status or error.status, {"detail": "Not Found"} if unrouted else body(error, request.method, request.path, sent))
        reply.headers.update(self.headers)
        reply.headers["X-Request-ID"] = sent
        return reply

    def response(self, reply: Reply, request: Request, base_url: str) -> Reply:
        if request.headers.get("x-original-host") in ROUTED_HOSTS:
            # SDK run authentication precedes this hook. Canonical compute
            # origins keep follow-up calls on the gateway's inspected route.
            return reply
        return super().response(reply, request, base_url)

    def rewrite(self, data, base_url: str):
        if isinstance(data, str):
            if data.startswith(account.UPSTREAM_WS):
                return base_url.replace("http", "ws", 1) + data[len(account.UPSTREAM_WS) :]
            return base_url + data[len(account.UPSTREAM) :] if data.startswith(account.UPSTREAM) else data
        if isinstance(data, dict):
            return {key: self.rewrite(value, base_url) for key, value in data.items()}
        if isinstance(data, list):
            return [self.rewrite(value, base_url) for value in data]
        return data
