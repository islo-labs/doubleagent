"""Serve a baked fixture with a fresh session; no snapshot storage or orchestration."""

import argparse
import base64
import copy
import hashlib
import json
import os
import stat
from urllib.parse import parse_qs, urlsplit

from doubleagent_sdk import BadRequest, Gap, Reply, Server
from doubleagent_sdk.server import CONTROL_HEADER, RUN_HEADER, Handler
from islo.auth import session_run_token

from dispatcher.service import Dispatcher


def credential(value):
    scheme, _, token = value.partition(" ")
    if scheme.lower() in ("bearer", "token"):
        return token.strip()
    if scheme.lower() == "basic":
        try:
            return base64.b64decode(token, validate=True).decode().split(":", 1)[1]
        except (ValueError, UnicodeError, IndexError):
            pass
    return ""


def control_token(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor) as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
            raise ValueError("control token must be a regular 0600 file owned by the serving user")
        token = handle.read().strip()
    if not token:
        raise ValueError("control token is empty")
    path.unlink()
    return token


def identity(world):
    return {
        "world_id": world["id"],
        "world_sha256": hashlib.sha256(json.dumps(world, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
    }


class BakedDispatcher(Dispatcher):
    def select(self, run, request):
        try:
            return super().select(run, request)
        except Gap:
            if "x-original-host" not in request.headers:
                return "github"
            raise

    def seed(self, run):
        super().seed(run)
        run.eval_calls = []

    def handle(self, run, request):
        from dispatcher.records import record

        name, state, reply, accepted = "dispatcher", None, Reply(500), False
        before = len(run.calls)
        try:
            name = self.select(run, request)
            child = run.services.get(name)
            state = getattr(child, name, None)
            reply = super().handle(run, request)
            accepted = self.ok(run, reply)
            return reply
        finally:
            gaps = run.calls[-1]["gap"] if len(run.calls) > before else ["dispatch failed"]
            run.eval_calls.append(record(run, name, state, request, accepted, reply, gaps))


class BakedHandler(Handler):
    def _body(self):
        if not hasattr(self, "cached_body"):
            self.cached_body = super()._body()
        return self.cached_body

    def _token(self, name):
        # Explicit SDK credentials always win, including invalid/duplicate ones.
        if self.headers.get_all(name):
            return super()._token(name)
        values = self.headers.get_all("Authorization", [])
        token = credential(values[0]) if len(values) == 1 else ""
        if name == CONTROL_HEADER:
            return token
        if name == RUN_HEADER:
            if urlsplit(self.path).path == "/auth/token" and self.command == "POST":
                from islo.service import json_body

                value = json_body(self._body(), self.headers.get("Content-Type", "")).get("access_key", "")
                return value if isinstance(value, str) else ""
            return session_run_token(token) or token
        return ""

    def control(self, path, body):
        if path == "/_doubleagent/seed":
            raise BadRequest("a baked world cannot be replaced or overlaid", 409)
        if self.command == "GET" and path == "/_doubleagent/health":
            return Reply(data={"ok": True})
        if self.command == "GET" and path == "/_doubleagent/session":
            run = self.server.baked_run
            with run.lock:
                if run.closed:
                    raise Gap("no baked session")
                worlds = run.world["services"]
                return Reply(
                    data={
                        "run_id": run.run_id,
                        "run_token": run.token,
                        "services": self.server.identities,
                        "version": "0.1.0",
                        "probes": {
                            "github": next(iter(worlds.get("github", {}).get("repos", {})), ""),
                            "islo": next(iter(worlds.get("islo", {}).get("factories", [])), {}).get("id", ""),
                        },
                    }
                )
        if self.command == "GET" and path == "/_doubleagent/calls":
            run_id = parse_qs(urlsplit(self.path).query).get("run_id", [""])[0]
            run = self.server.store.runs.get(run_id)
            if run is None:
                raise Gap("run not found")
            with run.lock:
                if run.closed:
                    raise Gap("run not found")
                return Reply(data={"calls": copy.deepcopy(run.eval_calls)})
        return super().control(path, body)


def baked_server(address, service, world, token, base_url):
    service.validate(world)
    identities = {name: identity(fixture) for name, fixture in world["services"].items()}
    server = Server(address, service, control_token=token, base_url=base_url, hosted=True)
    server.RequestHandlerClass = BakedHandler
    try:
        server.baked_run = server.store.seed(world)
        server.identities = identities
    except BaseException:
        server.server_close()
        raise
    return server


def main():
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--world", type=Path, required=True)
    parser.add_argument("--control-token-file", type=Path, required=True)
    parser.add_argument("--object-root", type=Path, required=True)
    parser.add_argument("--git-root", type=Path, required=True)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    server = baked_server(
        (args.host, args.port),
        BakedDispatcher(args.object_root, args.git_root),
        json.loads(args.world.read_text()),
        control_token(args.control_token_file),
        args.base_url,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
