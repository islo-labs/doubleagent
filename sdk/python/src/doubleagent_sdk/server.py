"""Plain HTTP front for docs/service-protocol.md."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .core import BadRequest, Gap, Reply, Request, Service, Store, json_body

CONTROL = "/_doubleagent"
CONTROL_HEADER = "X-Doubleagent-Control-Token"
RUN_HEADER = "X-Doubleagent-Run-Token"
MAX_BODY = 32 * 1024 * 1024
RESERVED_HEADERS = {
    "authorization",
    "host",
    "x-original-host",
    CONTROL_HEADER.lower(),
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-type",
    "expect",
}


def header_name(value: str) -> str:
    if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", value) or value.lower() in RESERVED_HEADERS:
        raise ValueError("invalid or reserved run-token header")
    return value


def origin(value: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or "?" in value
            or "#" in value
            or "\\" in value
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
            or (port is not None and port == 0)
        ):
            raise ValueError
    except ValueError:
        raise ValueError("base URL must be an HTTP(S) origin without credentials or path") from None
    return value.rstrip("/")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address,
        service: Service,
        *,
        control_token: str | None = None,
        run_token_header: str = RUN_HEADER,
        base_url: str | None = None,
        hosted: bool = False,
    ):
        if hosted and not control_token:
            raise ValueError("hosted mode requires DA_CONTROL_TOKEN")
        self.run_token_header = header_name(run_token_header)
        # Validate before opening a listener.
        public_url = origin(base_url) if base_url is not None else None
        if hosted and public_url is None:
            raise ValueError("hosted mode requires an explicit --base-url")
        super().__init__(address, Handler)
        host, port = self.server_address[:2]
        local_host = "127.0.0.1" if host == "0.0.0.0" else host
        self.base_url = public_url or f"http://{local_host}:{port}"
        self.store = Store(service, self.base_url, control_token)

    def server_close(self):
        super().server_close()
        self.store.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "DoubleAgentSDK/0.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(60)

    def log_message(self, *_):
        pass  # HTTP request lines/headers can carry credentials; no access log.

    def _token(self, name: str) -> str:
        values = self.headers.get_all(name, [])
        if len(values) != 1 or not values[0] or "," in values[0]:
            return ""
        return values[0]

    def _body(self) -> bytes:
        lengths = self.headers.get_all("Content-Length", [])
        encodings = self.headers.get_all("Transfer-Encoding", [])
        if len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings):
            raise BadRequest("ambiguous request framing", 400)
        if encodings:
            if encodings[0].lower() != "chunked":
                raise BadRequest("unsupported Transfer-Encoding", 411)
            return self._chunked()
        try:
            length = int(lengths[0]) if lengths else 0
        except ValueError:
            raise BadRequest("invalid Content-Length", 400) from None
        if not 0 <= length <= MAX_BODY:
            raise BadRequest("request exceeds body limit", 413)
        body = self.rfile.read(length)
        if len(body) != length:
            raise BadRequest("incomplete request body", 400)
        return body

    def _chunked(self) -> bytes:
        body = bytearray()
        while True:
            line = self.rfile.readline(65537)
            size_text = line.split(b";", 1)[0].strip()
            if (
                len(line) > 65536
                or not line.endswith(b"\r\n")
                or not re.fullmatch(b"[0-9a-fA-F]+", size_text)
            ):
                raise BadRequest("invalid chunk size", 400)
            size = int(size_text, 16)
            if len(body) + size > MAX_BODY:
                raise BadRequest("request exceeds body limit", 413)
            if size == 0:
                # Ignore trailers, bounded like ordinary HTTP headers.
                for _ in range(100):
                    trailer = self.rfile.readline(65537)
                    if trailer == b"\r\n":
                        return bytes(body)
                    if len(trailer) > 65536 or not trailer.endswith(b"\r\n"):
                        break
                raise BadRequest("invalid chunk trailers", 400)
            chunk = self.rfile.read(size)
            if len(chunk) != size or self.rfile.read(2) != b"\r\n":
                raise BadRequest("invalid chunk body", 400)
            body.extend(chunk)

    def do_GET(self):
        self.close_connection = True
        try:
            parsed = urlsplit(self.path)
            path = parsed.path
            control = path == CONTROL or path.startswith(CONTROL + "/")
            if control:
                expected = self.server.store.control_token
                if expected and not hmac.compare_digest(
                    self._token(CONTROL_HEADER).encode(), expected.encode()
                ):
                    return self.send_reply(Reply(401, {"message": "control credential required"}))
                reply = self.control(path, self._body())
            else:
                run = self.server.store.authenticate(self._token(self.server.run_token_header))
                if run is None:
                    return self.send_reply(Reply(401, {"message": "run credential required"}))
                request = Request(
                    self.command,
                    path,
                    parse_qs(parsed.query, keep_blank_values=True),
                    {k.lower(): ",".join(self.headers.get_all(k)) for k in self.headers},
                    self._body(),
                )
                reply = self.server.store.dispatch(run, request)
        except (Gap, BadRequest) as exc:
            reply = Reply(getattr(exc, "status", 404), {"message": str(exc)})
        except Exception:
            reply = Reply(500, {"message": "DoubleAgent internal error"})
        self.send_reply(reply)

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = do_CONNECT = do_GET

    def __getattr__(self, name):
        # BaseHTTPRequestHandler otherwise rejects unknown verbs before auth.
        if name.startswith("do_"):
            return self.do_GET
        raise AttributeError(name)

    def control(self, path: str, body: bytes) -> Reply:
        if self.command == "GET" and path == CONTROL + "/health":
            return Reply(data={"status": "healthy"})
        if self.command == "POST" and path == CONTROL + "/seed":
            run = self.server.store.seed(json_body(body))
            return Reply(201, {"run_id": run.run_id, "run_token": run.token})
        if self.command == "GET" and path == CONTROL + "/events":
            run_id = parse_qs(urlsplit(self.path).query).get("run_id", [""])[0]
            with self.server.store.lock:
                run = self.server.store.runs.get(run_id)
            if run is None:
                raise Gap("run not found")
            with run.lock:
                if run.closed:
                    raise Gap("run not found")
                return Reply(data={"events": self.server.store.service.events(run)})
        if self.command == "POST" and path == CONTROL + "/reset":
            self.server.store.reset(json_body(body).get("run_id"))
            return Reply(data={"status": "ok"})
        raise Gap("control route not found")

    def send_reply(self, reply: Reply):
        if reply.status in (204, 304):
            data, content_type = b"", "application/json"
        elif isinstance(reply.data, bytes):
            data, content_type = reply.data, "application/octet-stream"
        else:
            data, content_type = json.dumps(reply.data).encode(), "application/json"
        self.send_response(reply.status)
        for key, value in reply.headers.items():
            if key.lower() not in ("content-length", "connection", "transfer-encoding"):
                self.send_header(key, value)
        if not any(k.lower() == "content-type" for k in reply.headers):
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


def serve(service: Service, argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run a DoubleAgent fake over plain HTTP")
    parser.add_argument("--host", default=os.environ.get("DA_HOST") or "0.0.0.0")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", os.environ.get("DOUBLEAGENT_PORT", "8080"))),
    )
    parser.add_argument("--base-url", default=os.environ.get("DA_BASE_URL") or None)
    parser.add_argument(
        "--run-token-header", default=os.environ.get("DA_RUN_TOKEN_HEADER", RUN_HEADER)
    )
    parser.add_argument(
        "--hosted",
        action="store_true",
        default=os.environ.get("DA_HOSTED", "").lower() in ("1", "true"),
    )
    args = parser.parse_args(argv)
    try:
        server = Server(
            (args.host, args.port),
            service,
            control_token=os.environ.get("DA_CONTROL_TOKEN"),
            run_token_header=args.run_token_header,
            base_url=args.base_url,
            hosted=args.hosted,
        )
    except ValueError as exc:
        parser.error(str(exc))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
