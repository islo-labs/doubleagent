"""Compose service hooks, never proxy requests or share mutable worlds between runs."""

import copy
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from doubleagent.github.service import GitHub
from doubleagent_sdk import BadRequest, Gap, Reply, Run, Service
from islo.auth import session_run_token
from islo.service import Islo, credential
from linear.service import Linear

HOSTS = {
    "api.github.com": "github",
    "github.com": "github",
    "raw.githubusercontent.com": "github",
    "github.fake.islo.dev": "github",
    "api.linear.app": "linear",
    "linear.fake.islo.dev": "linear",
    "api.islo.dev": "islo",
    "islo.fake.islo.dev": "islo",
}
PREFIXES = {
    "/api/v3": "github",
    "/api/graphql": "github",
    "/graphql": "linear",
    **dict.fromkeys(
        ("/auth/token", "/factories", "/job-runs", "/compute-events", "/integrations", "/tenants", "/sandboxes"), "islo"
    ),
}


def hostname(value):
    # Accept only an authority, never a URL, userinfo, path or a list of hosts.
    if not value or any(c in value for c in "/\\@,?#") or any(c.isspace() for c in value):
        return ""
    try:
        parsed = urlsplit("//" + value)
        parsed.port
        return parsed.hostname or ""
    except ValueError:
        return ""


@dataclass
class DispatchReply(Reply):
    accepted: bool = True


class Dispatcher(Service):
    name = "dispatcher"

    def __init__(self, object_root, git_root):
        super().__init__()
        self.services = {"github": GitHub(object_root, git_root), "islo": Islo(), "linear": Linear()}

    def validate(self, world):
        if set(world) != {"services"} or not isinstance(world["services"], dict) or not world["services"]:
            raise BadRequest("seed needs a nonempty services object")
        for name, fixture in world["services"].items():
            if name not in self.services:
                raise BadRequest("unknown service in seed")
            self.services[name].validate(fixture)

    def seed(self, run):
        run.services = {}
        run.calls = []
        for name, fixture in run.world["services"].items():
            directory = run.directory / name
            directory.mkdir()
            child = Run(fixture, directory, run.token, run.base_url)
            # Register before seed so partial failures are cleaned by SDK Store.
            child.calls = []
            run.services[name] = child
            self.services[name].seed(child)

    def reset(self, run):
        for name, child in getattr(run, "services", {}).items():
            self.services[name].reset(child)

    def snapshot(self, run):
        return {
            name: service.snapshot(run.services[name])
            for name, service in self.services.items()
            if name in run.services
        }

    def restore(self, run, snapshot):
        for name, state in snapshot.items():
            self.services[name].restore(run.services[name], state)

    def select(self, run, request):
        original = request.headers.get("x-original-host")
        host = hostname(original if original is not None else request.headers.get("host", ""))
        if host in HOSTS:
            return HOSTS[host]
        if original is not None:
            raise Gap("no service claims the original host")
        # Legacy local prefix dispatch remains available with a valid SDK header.
        # An Islo-issued session beats path prefixes, but never selects a run.
        issued = session_run_token(credential(request.headers.get("authorization", "")))
        if issued == run.token:
            return "islo"
        for prefix, name in PREFIXES.items():
            if request.path == prefix or request.path.startswith(prefix + "/"):
                return name
        raise Gap("no service claims the host or path")

    def handle(self, run, request):
        name, gaps, state = "dispatcher", [], None
        try:
            name = self.select(run, request)
            if name not in run.services:
                raise Gap("service is not seeded in this run")
            service, child = self.services[name], run.services[name]
            # Direct canonical Host is also a claimed surface. SDK auth has
            # already succeeded; share Host values alone never select a fake.
            host = hostname(request.headers.get("x-original-host", request.headers.get("host", "")))
            if host in HOSTS:
                request = replace(request, headers={**request.headers, "x-original-host": host})
            try:
                reply = service.handle(child, request)
            except (Gap, BadRequest) as exc:
                if isinstance(exc, Gap):
                    gaps.append(str(exc) or "unsupported service request")
                reply = service.error(exc, request)
            state = getattr(child, name)
            gaps.extend(gap for gap in getattr(state, "gaps", []) if gap not in gaps)
            accepted = service.ok(child, reply)
            reply = service.response(reply, request, child.base_url)
            return DispatchReply(reply.status, reply.data, reply.headers, accepted)
        except Gap as exc:
            gaps.append(str(exc))
            return Reply(404, {"message": str(exc)})
        finally:
            # Metadata only: credentials, request bodies and query values can
            # contain secrets and do not belong in this diagnostic log.
            run.calls.append(
                {
                    "seq": len(run.calls) + 1,
                    "tool": name,
                    "kind": "unsupported" if gaps else "write" if getattr(state, "write", False) else "read",
                    "method": request.method,
                    "gap": gaps,
                }
            )

    def ok(self, run, reply):
        return getattr(reply, "accepted", True) and super().ok(run, reply)

    def events(self, run):
        return copy.deepcopy(run.calls)
