"""Run state and request transactions, extracted from the eval fake's core.

The eval implementation's Registry, Claim, call collection and vendor-specific
code deliberately do not form part of this package.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote


class Gap(Exception):
    """The fake does not support this request or its fixture lacks the resource."""


class BadRequest(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


@dataclass
class Reply:
    status: int = 200
    data: object = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]  # lower-case names; vendor Authorization is untouched
    body: bytes

    def json(self) -> dict:
        return json_body(self.body)


def json_body(body: bytes) -> dict:
    try:
        value = json.loads(body or b"{}")
    except (ValueError, UnicodeError):
        raise BadRequest("invalid JSON body", 400) from None
    if not isinstance(value, dict):
        raise BadRequest("body must be an object", 400)
    return value


@dataclass(frozen=True)
class Route:
    method: str
    template: str
    pattern: re.Pattern
    handler: Callable
    specificity: tuple


class Router:
    """An instance-owned @route registry. Literals beat parameters and paths.

    Parameters are strings: {name} matches a segment, {number:int} digits, and
    {tail:path} one or more characters including slashes. Equal specificity
    keeps registration order. Literal template characters are escaped.
    """

    def __init__(self):
        self.routes: list[Route] = []

    def route(self, method: str, template: str):
        method = method.upper()
        template = template.rstrip("/") or "/"
        if not template.startswith("/"):
            raise ValueError("route template must start with /")
        if any(r.method == method and r.template == template for r in self.routes):
            raise ValueError("duplicate route")
        pieces, score, names = [], [], set()
        for segment in template.split("/")[1:]:
            parameter = re.fullmatch(r"\{([A-Za-z_]\w*)(?::(int|path))?\}", segment)
            if parameter:
                name, kind = parameter.groups()
                if name in names:
                    raise ValueError("duplicate route parameter")
                names.add(name)
                pattern = {None: "[^/]+", "int": "[0-9]+", "path": ".+"}[kind]
                pieces.append(f"(?P<{name}>{pattern})")
                score.append({None: 1, "int": 2, "path": 0}[kind])
            else:
                if "{" in segment or "}" in segment:
                    raise ValueError("invalid route parameter")
                pieces.append(re.escape(segment))
                score.append(3)
        pattern = re.compile("^/" + "/".join(pieces) + "$")

        def register(handler):
            self.routes.append(Route(method, template, pattern, handler, tuple(score)))
            self.routes.sort(key=lambda r: r.specificity, reverse=True)
            return handler

        return register

    def match(self, method: str, path: str) -> tuple[Route, dict[str, str]] | None:
        path = path.rstrip("/") or "/"
        for entry in self.routes:
            found = entry.pattern.fullmatch(path) if entry.method == method else None
            if found:
                return entry, {k: unquote(v) for k, v in found.groupdict().items()}
        return None


class Run:
    def __init__(self, world: dict, directory: Path, token: str, base_url: str):
        self.world = copy.deepcopy(world)
        self.directory = directory
        self.run_id = directory.name
        self.token = token
        self.base_url = base_url
        self.lock = threading.RLock()
        self.closed = False


class Service:
    """Override hooks for vendor errors, logical failures or private resources."""

    def __init__(self, *, github_rest: bool = False):
        self.router = Router()
        self.github_rest = github_rest

    def route(self, method: str, template: str):
        return self.router.route(method, template)

    def validate(self, world: dict) -> None:
        """Raise BadRequest for invalid fixtures, before any run is published."""

    def seed(self, run: Run) -> None:
        """Initialize extra state/private files from run.world, never global state."""

    def reset(self, run: Run) -> None:
        """Release resources outside run.directory; that directory is auto-removed."""

    def snapshot(self, run: Run) -> object:
        return copy.deepcopy(run.world)

    def restore(self, run: Run, snapshot: object) -> None:
        run.world = snapshot

    def ok(self, run: Run, reply: Reply) -> bool:
        """Override for APIs such as GraphQL that reject writes with HTTP 200."""
        return reply.status < 400

    def error(self, exc: Gap | BadRequest, request: Request) -> Reply:
        if isinstance(exc, Gap):
            return Reply(404, {"message": "Not Found"})
        return Reply(exc.status, {"message": str(exc)})

    def rewrite(self, data: object, base_url: str) -> object:
        """Optionally rewrite fake-owned URLs; external links must stay intact."""
        return data

    def events(self, run: Run) -> list[dict]:
        """Optional control-authenticated diagnostics; never include credentials."""
        raise Gap("events are not supported")

    def response(self, reply: Reply, request: Request, base_url: str) -> Reply:
        """Prepare advertised URLs after the handler, inside the transaction."""
        return Reply(reply.status, self.rewrite(copy.deepcopy(reply.data), base_url), dict(reply.headers))

    def handle(self, run: Run, request: Request) -> Reply:
        path = request.path
        if self.github_rest and (path == "/api/v3" or path.startswith("/api/v3/")):
            path = path[len("/api/v3") :] or "/"
            request = Request(request.method, path, request.query, request.headers, request.body)
        matched = self.router.match(request.method, path)
        if matched is None:
            raise Gap("route is not supported")
        route, params = matched
        return route.handler(run, request, params)


class Store:
    """Single-service run storage. Reset and requests share each run's lock."""

    def __init__(self, service: Service, base_url: str, control_token: str | None = None):
        self.service = service
        self.base_url = base_url
        self.control_token = control_token
        self.runs: dict[str, Run] = {}
        self.tokens: dict[str, str] = {}
        self.lock = threading.RLock()
        self._root = tempfile.TemporaryDirectory(prefix="doubleagent-")

    def seed(self, world: dict) -> Run:
        world = copy.deepcopy(world)
        if not isinstance(world, dict):
            raise BadRequest("world must be an object", 400)
        self.service.validate(world)
        token = secrets.token_urlsafe(32)
        while token == self.control_token:
            token = secrets.token_urlsafe(32)
        directory = Path(tempfile.mkdtemp(dir=self._root.name))
        run = Run(world, directory, token, self.base_url)
        try:
            self.service.seed(run)
        except Exception:
            try:
                self.service.reset(run)
            finally:
                shutil.rmtree(directory, ignore_errors=True)
            raise
        with self.lock:
            self.runs[run.run_id] = run
            self.tokens[run.token] = run.run_id
        return run

    def authenticate(self, token: str) -> Run | None:
        with self.lock:
            return self.runs.get(self.tokens.get(token, ""))

    def reset(self, run_id: str) -> None:
        if not isinstance(run_id, str) or not run_id:
            raise BadRequest("run_id must be a nonempty string", 400)
        with self.lock:
            run = self.runs.get(run_id)
        if run is None:
            return
        with run.lock:
            if run.closed:
                return
            run.closed = True
            with self.lock:
                self.runs.pop(run_id, None)
                self.tokens.pop(run.token, None)
            try:
                self.service.reset(run)
            finally:
                shutil.rmtree(run.directory, ignore_errors=True)

    def dispatch(self, run: Run, request: Request) -> Reply:
        with run.lock:
            if run.closed:
                return Reply(401, {"message": "run credential required"})
            snapshot = self.service.snapshot(run)
            try:
                try:
                    reply = self.service.handle(run, request)
                except (Gap, BadRequest) as exc:
                    reply = self.service.error(exc, request)
                    self.service.restore(run, snapshot)
                    return copy.deepcopy(reply)
                if not self.service.ok(run, reply):
                    self.service.restore(run, snapshot)
                reply = self.service.response(reply, request, run.base_url)
                # Detect serialization failures inside the transaction as well.
                if not isinstance(reply.data, bytes):
                    json.dumps(reply.data)
                return reply
            except Exception:
                self.service.restore(run, snapshot)
                return Reply(500, {"message": "DoubleAgent internal error"})

    def close(self) -> None:
        for run_id in list(self.runs):
            self.reset(run_id)
        self._root.cleanup()
