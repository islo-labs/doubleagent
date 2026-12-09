"""Local check instrumentation, never installed in the service HTTP front.

The production service has no call log or credential/path routing. This observer
lets moved compatibility assertions inspect dispatch; the loopback proxy stands
in for the gateway by injecting the configured run header for the real CLI.
"""

from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from doubleagent_sdk import Gap, Server, Store

from islo.service import Islo


class RecordingIslo(Islo):
    def handle(self, run, request):
        run.islo.gap = False
        try:
            return super().handle(run, request)
        except Gap:
            run.islo.gap = True
            raise


class RecordingStore(Store):
    def seed(self, world):
        run = super().seed(world)
        run.calls = []
        run.services = {"islo": run.islo}
        return run

    def get(self, run_id):
        return self.runs[run_id]

    def dispatch(self, run, request):
        with run.lock:
            reply = super().dispatch(run, request)
            if reply.status == 401:
                return reply
            state = run.islo
            gap = state.gap
            record = {
                "tool": "islo",
                "argv": [request.method, request.path],
                "kind": "unsupported" if gap else "write" if state.write else "read",
                "write": state.write,
                "status": reply.status,
                "ok": reply.status < 400,
                "route": state.route,
                "request_id": request.headers.get("x-request-id"),
                "request": {"method": request.method},
            }
            if gap:
                record["gap"] = ["route is not supported"]
            if state.body is not None:
                record["request"]["body"] = deepcopy(state.body)
            if state.effect and reply.status < 400:
                record["effect"] = deepcopy(state.effect)
            run.calls.append(record)
            return reply


@contextmanager
def running_server(*, record=False, run_token_header="X-Doubleagent-Run-Token", base_url=None):
    server = Server(("127.0.0.1", 0), Islo(), control_token="control", run_token_header=run_token_header, base_url=base_url)
    if record:
        server.store.close()
        server.store = RecordingStore(RecordingIslo(), server.base_url, "control")
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def gateway(server, token):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", server.run_token_header.lower())}
            headers[server.run_token_header] = token
            headers["X-Original-Host"] = "api.islo.dev"
            request = Request(server.base_url + self.path, body or None, headers, method=self.command)
            try:
                response = urlopen(request, timeout=30)
            except HTTPError as exc:
                response = exc
            with response:
                data = response.read()
                self.send_response(response.status)
                for key, value in response.headers.items():
                    if key.lower() not in ("content-length", "connection", "transfer-encoding", "server", "date"):
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{proxy.server_port}"
    # Advertised compute API URLs must return through the same gateway injector.
    server.store.base_url = url
    for run in server.store.runs.values():
        run.base_url = url
    thread = Thread(target=lambda: proxy.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield url
    finally:
        proxy.shutdown()
        thread.join()
        proxy.server_close()
