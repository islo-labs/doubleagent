"""Preloaded fake APIs for legacy eval clients; no builder or sandbox lifecycle."""

import argparse
import copy
import hashlib
import json
import os
import re
import ssl
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from doubleagent_sdk import BadRequest, Gap, Reply
from doubleagent_sdk.core import json_body
from doubleagent_sdk.server import CONTROL_HEADER, Handler, Server
from islo.auth import run_token
from islo.service import credential

from dispatcher.service import Dispatcher

VERSION = "0.1.0"


def digest(world):
    return hashlib.sha256(json.dumps(world, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class EvalDispatcher(Dispatcher):
    """Explicit compatibility mode; the normal dispatcher remains header-only."""

    def seed(self, run):
        run.identities = {
            name: {"world_id": world["id"], "world_sha256": digest(world)}
            for name, world in run.world["services"].items()
        }
        super().seed(run)

    def select(self, run, request):
        if "x-original-host" not in request.headers and re.match(r"^/[^/]+/[^/]+\.git/", request.path):
            return "github"
        return super().select(run, request)

    def handle(self, run, request):
        start, reply = len(run.calls), None
        try:
            reply = super().handle(run, request)
            return reply
        finally:
            metadata = run.calls.pop() if len(run.calls) > start else {}
            name = metadata.get("tool", "dispatcher")
            child = run.services.get(name)
            state = getattr(child, name, None)
            gaps = metadata.get("gap", [])
            ok = reply is not None and self.ok(run, reply)
            write = bool(state and state.write)
            record = {
                "seq": len(run.calls) + 1,
                "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "tool": "doubleagent" if name == "dispatcher" else name,
                "argv": [request.method, request.path],
                "kind": "unsupported" if gaps else "write" if write else "read",
                "world": state.world_id if state else None,
                "cwd": None,
                "ok": ok,
                "exit_code": 0 if ok else 1,
                "status": reply.status if reply is not None else 500,
                "write": write,
                "route": state.route if state else None,
                "request": {"method": request.method, "path": request.path, "query": copy.deepcopy(request.query)},
            }
            if request.headers.get("x-request-id"):
                record["request_id"] = request.headers["x-request-id"]
            if state and state.body is not None:
                record["request"]["body"] = copy.deepcopy(state.body)
            if gaps:
                record["gap"] = list(gaps)
            if state and state.effect and ok:
                effect = copy.deepcopy(state.effect)
                if "x-original-host" not in request.headers:
                    effect = self.services[name].rewrite(effect, child.base_url)
                record["effect"] = effect
            run.calls.append(record)


class EvalHandler(Handler):
    def _body(self):
        if not hasattr(self, "_cached_body"):
            self._cached_body = super()._body()
        return self._cached_body

    def _token(self, name):
        # Present invalid/duplicate SDK headers must never be rescued by aliases.
        if self.headers.get_all(name):
            return super()._token(name)
        authorization = super()._token("Authorization")
        if name == CONTROL_HEADER:
            return credential(authorization)
        if name == self.server.run_token_header:
            if self.command == "POST" and urlsplit(self.path).path.rstrip("/") == "/auth/token":
                media = self.headers.get("Content-Type", "").split(";", 1)[0]
                raw = self._body()
                if media == "application/x-www-form-urlencoded":
                    return parse_qs(raw.decode()).get("access_key", [""])[-1]
                return str(json_body(raw).get("access_key", ""))
            value = credential(authorization) if " " in authorization else authorization
            return run_token(value)
        return ""

    def control(self, path, body):
        server, store = self.server, self.server.store
        if self.command == "POST" and path == "/_doubleagent/seed":
            raise BadRequest("a loaded world cannot be replaced or overlaid", 409)
        if self.command == "GET" and path == "/_doubleagent/health":
            return Reply(data={"ok": True})
        if self.command == "GET" and path == "/_doubleagent/version":
            return Reply(data={"version": VERSION, "protocol_version": 1})
        if self.command == "GET" and path == "/_doubleagent/session":
            run = server.loaded_run
            with run.lock:
                if run.closed:
                    raise Gap("no loaded session")
                worlds = run.world["services"]
                return Reply(
                    data={
                        "run_id": run.run_id,
                        "run_token": run.token,
                        "services": run.identities,
                        "version": VERSION,
                        "probes": {
                            "github": next(iter(worlds.get("github", {}).get("repos", {})), ""),
                            "islo": next(iter(worlds.get("islo", {}).get("factories", [])), {}).get("id", ""),
                        },
                    }
                )
        if self.command == "GET" and path == "/_doubleagent/calls":
            run_id = parse_qs(urlsplit(self.path).query).get("run_id", [""])[0]
            with store.lock:
                run = store.runs.get(run_id)
            if run is None:
                raise Gap("run not found")
            with run.lock:
                if run.closed:
                    raise Gap("run not found")
                return Reply(data={"calls": copy.deepcopy(run.calls)})
        return super().control(path, body)


def read_control_token(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor) as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
            raise ValueError("control token must be a regular 0600 file owned by the server user")
        token = handle.read().strip()
    path.unlink()
    if not token:
        raise ValueError("control token is empty")
    return token


def create_server(args):
    token = read_control_token(args.control_token_file)
    envelope = json.loads(args.loaded_world.read_text())
    service = EvalDispatcher(args.object_root, args.git_root)
    service.validate(envelope)
    server = Server((args.host, args.port), service, control_token=token, base_url=args.base_url)
    server.RequestHandlerClass = EvalHandler
    try:
        if args.cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(args.cert, args.key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            if args.base_url is None:
                server.base_url = f"https://localhost:{server.server_port}"
                server.store.base_url = server.base_url
        args.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        server.store._root.cleanup()
        server.store._root = tempfile.TemporaryDirectory(prefix="session-", dir=args.root)
        server.loaded_run = server.store.seed(envelope)
        # Legacy Islo clients interpret a JWT-shaped access key as a cached JWT.
        while server.loaded_run.token.startswith("eyJ"):
            server.store.reset(server.loaded_run.run_id)
            server.loaded_run = server.store.seed(envelope)
        return server
    except BaseException:
        server.server_close()
        raise


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--base-url")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--git-root", type=Path, required=True)
    parser.add_argument("--object-root", type=Path, required=True)
    parser.add_argument("--loaded-world", type=Path, required=True)
    parser.add_argument("--control-token-file", type=Path, required=True)
    parser.add_argument("--cert", type=Path)
    parser.add_argument("--key", type=Path)
    args = parser.parse_args(argv)
    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key must be supplied together")
    return args


def main():
    server = create_server(parse_args())
    print(json.dumps({"port": server.server_port, "version": VERSION}), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
