"""Test-only observer and gateway stand-in for unchanged eval test bodies.

The deployed entry point uses SDK Server directly: no TLS, legacy credentials,
seed envelopes or HTTP call log. This harness translates the eval tests' legacy
client credentials into the SDK header and records replies under the SDK lock.
"""

import base64
import copy
import json
import ssl
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from doubleagent_sdk import Gap, Reply
from doubleagent_sdk import Store as SDKStore
from doubleagent_sdk.server import Handler, Server

from doubleagent.github.service import GitHub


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


class RecordingGitHub(GitHub):
    def handle(self, run, request):
        try:
            return super().handle(run, request)
        except Gap as exc:
            run.github.gaps.append(str(exc) or f"no data for {run.github.route}")
            raise


class RecordingStore(SDKStore):
    def seed(self, world):
        run = super().seed(world)
        run.calls = []
        return run

    def dispatch(self, run, request):
        with run.lock:
            reply = super().dispatch(run, request)
            state = run.github
            ok = self.service.ok(run, reply)
            record = {
                "seq": len(run.calls) + 1,
                "tool": "github",
                "argv": [request.method, request.path],
                "kind": "unsupported" if state.gaps else "write" if state.write else "read",
                "world": state.world_id,
                "ok": ok,
                "exit_code": 0 if ok else 1,
                "status": reply.status,
                "write": state.write,
                "route": state.route,
                "request": {"method": request.method, "path": request.path, "query": request.query},
            }
            if state.body is not None:
                record["request"]["body"] = copy.deepcopy(state.body)
            if state.gaps:
                record["gap"] = list(state.gaps)
            if state.effect and ok:
                record["effect"] = copy.deepcopy(state.effect)
            if request.headers.get("x-request-id"):
                record["request_id"] = request.headers["x-request-id"]
            run.calls.append(record)
            return reply


class Store:
    """Fixture API adapter; all isolation, locks and transactions are SDK-owned."""

    def __init__(self, control_token, root, object_root=None, git_root=None):
        self.root = Path(root)
        self.object_root = Path(object_root) if object_root else self.root / "objects"
        self.git_root = Path(git_root) if git_root else self.root / "git"
        self.sdk = RecordingStore(RecordingGitHub(self.object_root, self.git_root), "http://127.0.0.1", control_token)
        self.runs = self.sdk.runs

    def seed(self, world):
        return self.sdk.seed(world).github

    def reset(self, run_id):
        self.sdk.reset(run_id)


class GatewayHandler(Handler):
    def _token(self, name):
        if name in self.headers:
            return super()._token(name)
        return credential(self.headers.get("Authorization", ""))

    def control(self, path, body):
        if self.command == "GET" and path == "/_doubleagent/calls":
            run_id = parse_qs(urlsplit(self.path).query).get("run_id", [""])[0]
            run = self.server.store.runs[run_id]
            with run.lock:
                return Reply(data={"calls": copy.deepcopy(run.calls)})
        if self.command == "POST" and path == "/_doubleagent/seed":
            data = json.loads(body)
            body = json.dumps(data.get("world", data)).encode()
            reply = super().control(path, body)
            reply.data["version"] = "github-sdk"
            return reply
        reply = super().control(path, body)
        if path == "/_doubleagent/reset":
            reply.data = {"ok": True}
        return reply

    def send_reply(self, reply):
        if reply.status == 401 and not self.path.startswith("/_doubleagent"):
            reply.headers["WWW-Authenticate"] = 'Basic realm="DoubleAgent"'
        super().send_reply(reply)


@contextmanager
def running_server(store, cert=None, key=None):
    server = Server(("127.0.0.1", 0), store.sdk.service, control_token=store.sdk.control_token)
    server.store.close()
    server.store = store.sdk
    server.RequestHandlerClass = GatewayHandler
    if cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.base_url = f"https://localhost:{server.server_port}"
    store.sdk.base_url = server.base_url
    for run in store.runs.values():
        run.base_url = server.base_url
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield server.base_url
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def gateway(backend, cert, key, *, port=18440, run_header="X-Doubleagent-Run-Token"):
    """TLS ingress for real clients; only tests translate their legacy credentials."""
    from http.server import ThreadingHTTPServer
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    class Forward(Handler):
        def do_GET(self):
            headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", "content-length", "transfer-encoding", run_header.lower(), "x-original-host")}
            headers[run_header] = credential(self.headers.get("Authorization", ""))
            headers["X-Original-Host"] = "github.com" if ".git/" in self.path else "api.github.com"
            request = Request(backend + self.path, self._body() or None, headers, method=self.command)
            try:
                response = urlopen(request, timeout=60)
            except HTTPError as exc:
                response = exc
            with response:
                extra = {k: v for k, v in response.headers.items() if k.lower() not in ("server", "date", "content-length", "connection", "transfer-encoding")}
                if response.status == 401:
                    extra["WWW-Authenticate"] = 'Basic realm="DoubleAgent"'
                self.send_reply(Reply(response.status, response.read(), extra))

        do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    server = ThreadingHTTPServer(("127.0.0.1", port), Forward)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield f"https://localhost:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
