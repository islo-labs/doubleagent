"""GitHub as a DoubleAgent service: REST under /api/v3, GraphQL at /api/graphql, and git smart HTTP."""

from __future__ import annotations

import copy
import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

from doubleagent_sdk import BadRequest, Gap, Reply, Request, Service
from graphql import get_operation_ast, parse

from doubleagent.github import git, graphql, raw, rest
from doubleagent.github.run import GitHubRun
from doubleagent.github.support import json_body

_RESOURCES = {"label": ("Label", "name"), "title": ("Milestone", "title"), "tag_name": ("Release", "tag_name")}


def validation(message: str) -> dict:
    """GitHub's 422 body: a message plus errors[] with resource, field and code when the failure is a known kind."""
    match = re.fullmatch(r"Validation Failed: (?:(\w+) )?(\w+) (already_exists|invalid|missing|missing_field)", message)
    if not match:
        return {"message": message}
    word = match[2]
    if match[1] in ("label", "milestone", "release"):
        word = {"label": "name", "milestone": "title", "release": "tag_name"}[match[1]] if word == match[1] else word
    resource, field = _RESOURCES.get(word, _RESOURCES.get(match[1] or "", (None, word)))
    error = {"resource": resource or (match[1] or "Issue").title(), "code": match[3], "field": field}
    return {"message": "Validation Failed", "errors": [error], "documentation_url": "https://docs.github.com/rest"}


def _rewrite(value, base: str):
    if isinstance(value, str):
        origin = re.match(r"\Ahttps://(api\.github\.com|github\.com|uploads\.github\.com)(?=[/?#]|\Z)", value)
        if origin:
            prefix = {"api.github.com": "/api/v3", "uploads.github.com": "/api/uploads"}.get(origin[1], "")
            return base + prefix + value[origin.end() :]
        if value.startswith("git@github.com:"):
            return base + "/" + value[len("git@github.com:") :]
        if value.startswith("https://raw.githubusercontent.com/"):
            parts = value[len("https://raw.githubusercontent.com/") :].split("/", 3)
            if len(parts) == 4:
                return f"{base}/api/v3/repos/{parts[0]}/{parts[1]}/contents/{parts[3]}?ref={parts[2]}&raw=1"
        return value
    if isinstance(value, dict):
        return {key: _rewrite(child, base) for key, child in value.items()}
    if isinstance(value, list):
        return [_rewrite(child, base) for child in value]
    return value


def _validate(raw: dict) -> None:
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("id"), str) or not raw["id"]:
        raise BadRequest("world needs version=1 and a nonempty id")
    if not isinstance(raw.get("repos"), dict):
        raise BadRequest("world.repos must be an object")
    for name, repo in raw["repos"].items():
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name) or any(p in (".", "..") for p in name.split("/")):
            raise BadRequest("invalid repository name")
        if not isinstance(repo, dict):
            raise BadRequest("repository must be an object")
        for collection in ("issues", "pulls", "files", "contents"):
            if collection in repo and not isinstance(repo[collection], dict):
                raise BadRequest(f"{collection} must be an object")
        for collection in ("comments", "reviews", "review_comments", "check_runs", "workflow_runs", "jobs", "artifacts", "releases"):
            if collection in repo and (not isinstance(repo[collection], list) or not all(isinstance(x, dict) for x in repo[collection])):
                raise BadRequest(f"{collection} must be an array of objects")


class GitHub(Service):
    name = "github"
    headers = {"X-GitHub-Request-Id": "DOUBLEAGENT", "X-GitHub-Enterprise-Version": "3.20.0"}

    def validate(self, world: dict) -> None:
        _validate(world)

    def __init__(self, object_root: Path, git_root: Path):
        super().__init__()
        self.object_root = Path(object_root)
        self.git_root = Path(git_root)

    def seed(self, run):
        run.github = GitHubRun(run, self.object_root)
        git.materialize(run.github, self.git_root)

    def handle(self, run, request):
        state = run.github
        state.begin()
        # Keep stored object URLs canonical even when a local client creates
        # them; response adaptation below is per request, never persisted.
        state.routed = True
        state.write = self.classify(state, request.method, request.path, request.query)
        try:
            reply = self.serve(state, request)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            return Reply(422, {"message": "invalid request: " + str(exc)[:200]}, dict(self.headers))
        reply.headers.update(self.headers)
        return reply

    def classify(self, state: GitHubRun, method: str, path: str, query: dict[str, list[str]]) -> bool:
        if re.match(r"^/[^/]+/[^/]+\.git/", path):
            return "git-receive-pack" in path or "git-receive-pack" in query.get("service", [])
        return method not in ("GET", "HEAD")

    def snapshot(self, run):
        state = run.github
        refs = {name: git.refs(state, name) for name, repo in state.repos.items() if "git" in repo}
        return copy.deepcopy(state.world), refs

    def restore(self, run, snapshot) -> None:
        state = run.github
        state.world, refs = snapshot
        if refs:
            git.restore_refs(state, refs)

    def serve(self, state: GitHubRun, request: Request) -> Reply:
        path, content_type = request.path, request.headers.get("content-type", "")
        original = request.headers.get("x-original-host")
        if original is not None and not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", original):
            raise Gap("unknown GitHub surface")
        try:
            authority = urlsplit("//" + (original or ""))
            authority.port
            host = authority.hostname
        except ValueError:
            raise Gap("unknown GitHub surface") from None
        if host == "raw.githubusercontent.com":
            return raw.serve(state, request)
        if host == "github.fake.islo.dev":
            host = "api.github.com" if not re.match(r"^/[^/]+/[^/]+\.git/", path) else "github.com"
        if host not in (None, "api.github.com", "github.com"):
            raise Gap("unknown GitHub surface")
        is_git = bool(re.match(r"^/[^/]+/[^/]+\.git/", path))
        if (host == "api.github.com" and is_git) or (host == "github.com" and not is_git):
            raise Gap("route is not supported on this GitHub surface")
        if path in ("/api/graphql", "/graphql", "/api/v3/graphql"):
            if request.method != "POST":
                raise BadRequest("GraphQL requires POST", 405)
            state.body = payload = json_body(request.body, content_type)
            try:
                operation = get_operation_ast(parse(payload.get("query", "")), payload.get("operationName"))
                state.write = operation is not None and operation.operation.value == "mutation"
            except Exception:
                state.write = False
            try:
                return graphql.serve(state, payload)
            finally:
                # A mutation may be served through the REST handlers; the call is still a GraphQL one.
                state.route = "/api/graphql"
        if is_git:
            if state.write:
                state.body = {"bytes": len(request.body), "sha256": hashlib.sha256(request.body).hexdigest()}
            return git.serve(state, request.method, path, request.query, request.body, request.headers)
        payload = json_body(request.body, content_type)
        if state.write:
            state.body = payload
        if path == "/api/v3" or path.startswith("/api/v3/"):
            path = path[len("/api/v3") :] or "/"
        return rest.serve(state, request.method, path, request.query, payload, request.headers)

    def error(self, exc: Gap | BadRequest, request: Request) -> Reply:
        if isinstance(exc, Gap):
            return Reply(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest", "status": "404"}, dict(self.headers))
        return Reply(exc.status, validation(str(exc)) if exc.status == 422 else {"message": str(exc)}, dict(self.headers))

    def ok(self, run, reply: Reply) -> bool:
        state = run.github
        return super().ok(run, reply) and not (state.effect and state.effect.get("rejected")) and not (isinstance(reply.data, dict) and reply.data.get("errors"))

    def rewrite(self, data, base_url: str):
        return _rewrite(data, base_url)

    def response(self, reply: Reply, request: Request, base_url: str) -> Reply:
        if request.headers.get("x-original-host"):
            # This context is consumed only after SDK run authentication.
            return reply
        reply = super().response(reply, request, base_url)
        reply.headers = {key: value.replace("<https://api.github.com/", f"<{base_url}/api/v3/") if key.lower() == "link" else _rewrite(value, base_url) for key, value in reply.headers.items()}
        return reply
