"""Route registry: how an endpoint is declared (``@route`` / ``@repo_route``), matched and served.

Every endpoint is declared once with ``@route`` (absolute path) or ``@repo_route`` (under ``/repos/{repo}``):
the HTTP method, a path template and the handler that serves it. ``serve`` looks a request up here, so an
endpoint never depends on which router module declares it or in what order. The registry also answers
"what do we serve?" (``routes()``, the generated table in docs/api.md, the tests) and gives every call-log
record a route template (``run.route``).

Template placeholders:
  {name}        one path segment
  {name:int}    digits
  {name:path}   the rest of the path, may contain slashes
  {name:sha}    a full object id
  {repo:repo}   owner/name
When several templates match one request, the one with the most literal characters wins, so
``/commits/{ref:path}/check-runs`` beats ``/commits/{ref:path}``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import unquote

from doubleagent.store import Gap

_PARAM = re.compile(r"\{(\w+)(?::(\w+))?\}")
_KINDS = {"": r"[^/]+", "int": r"\d+", "path": r".+", "sha": r"[0-9a-f]{40,64}", "repo": r"[^/]+/[^/]+"}
_REPO_PATH = re.compile(r"/repos/([^/]+/[^/]+)(?:/.*)?")


@dataclass(frozen=True)
class Route:
    method: str
    template: str  # as registered, kinds included: /repos/{repo:repo}/pulls/{number:int}
    handler: Callable
    pattern: re.Pattern
    needs_git: bool  # no sparse fallback: serve only when the repo has git history in the world
    fixed: dict  # extra keyword arguments the handler always gets from this template

    @property
    def display(self) -> str:
        return _PARAM.sub(lambda match: "{" + match.group(1) + "}", self.template)

    @property
    def specificity(self) -> int:
        return len(_PARAM.sub("", self.template))

    @property
    def summary(self) -> str:
        lines = (self.handler.__doc__ or "").strip().splitlines()
        return lines[0] if lines else ""


ROUTES: list[Route] = []


def _compile(template: str) -> re.Pattern:
    parts, position = [], 0
    for match in _PARAM.finditer(template):
        parts.append(re.escape(template[position : match.start()]))
        parts.append(f"(?P<{match.group(1)}>{_KINDS[match.group(2) or '']})")
        position = match.end()
    parts.append(re.escape(template[position:]))
    return re.compile("".join(parts))


def _register(method: str, template: str, needs_git: bool, fixed: dict):
    def add(handler):
        if any(item.method == method and item.template == template for item in ROUTES):
            raise ValueError(f"route registered twice: {method} {template}")
        ROUTES.append(Route(method, template, handler, _compile(template), needs_git, fixed))
        ROUTES.sort(key=lambda item: -item.specificity)  # stable: ties keep registration order
        return handler

    return add


def route(method: str, template: str, *, needs_git: bool = False, **fixed):
    return _register(method, template, needs_git, fixed)


def repo_route(method: str, template: str, *, needs_git: bool = False, **fixed):
    return _register(method, "/repos/{repo:repo}" + template, needs_git, fixed)


def _normalize(path: str) -> str:
    return unquote(path).rstrip("/") or "/"


def _match(method: str, path: str):
    for candidate in ROUTES:
        if candidate.method == method:
            found = candidate.pattern.fullmatch(path)
            if found:
                return candidate, found.groupdict()
    return None


def match_route(method: str, path: str):
    """The route that serves ``method path`` (path below /api/v3) and its path parameters, or None."""
    return _match("GET" if method == "HEAD" else method, _normalize(path))


def routes() -> list[tuple[str, str, bool, str]]:
    """(method, template, needs_git, summary) for every registered route, sorted by path."""
    return [(item.method, item.display, item.needs_git, item.summary) for item in sorted(ROUTES, key=lambda item: (item.display, item.method))]


def route_table() -> str:
    lines = ["| Method | Path | Needs git | Serves |", "| --- | --- | --- | --- |"]
    for method, path, needs_git, summary in routes():
        lines.append(f"| {method} | `{path}` | {'yes' if needs_git else ''} | {summary} |")
    return "\n".join(lines)


class Ctx:
    """One request: the run, the repository a /repos/... path names, and the request parts."""

    def __init__(self, run, method, path, query, body, headers, full_name, repo):
        self.run, self.method, self.path = run, method, path
        self.query, self.body, self.headers = query, body, headers
        self.full_name, self.repo = full_name, repo

    @property
    def metadata(self):
        return self.repo.get("repository", {})

    @property
    def suffix(self) -> str:
        return self.path[len("/repos/" + self.full_name) :]


def serve(run, method, path, query, body, headers):
    """Serve one REST request from the registry. Unknown routes and absent objects are coverage gaps."""
    method = "GET" if method == "HEAD" else method
    path = _normalize(path)
    scoped = _REPO_PATH.fullmatch(path)
    repo = run.repo(scoped.group(1)) if scoped else None  # a repository outside the world is a gap first
    found = _match(method, path)
    if found is None:
        raise Gap(f"no REST route for {method} {path}")
    matched, params = found
    run.route = matched.display
    full_name = params.pop("repo", None)
    if matched.needs_git and not repo.get("git"):
        raise Gap(f"repository {full_name} has no git history in world {run.world_id}")
    ctx = Ctx(run, method, path, query, body, headers, full_name, repo)
    return matched.handler(ctx, **params, **matched.fixed)
