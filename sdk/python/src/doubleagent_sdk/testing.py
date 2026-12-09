"""Reusable, black-box protocol tests; vendor fidelity tests belong to a fake."""

from __future__ import annotations

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .core import Reply
from .server import CONTROL_HEADER, RUN_HEADER


class Client:
    def __init__(
        self, base_url: str, *, control_token: str | None = None, run_token_header: str = RUN_HEADER
    ):
        self.base_url = base_url.rstrip("/")
        self.control_token = control_token
        self.run_token_header = run_token_header

    def request(self, method, path, body=None, *, token=None, control=False, headers=None) -> Reply:
        extra = dict(headers or {})
        if body is not None:
            extra["Content-Type"] = "application/json"
        if token is not None:
            extra[self.run_token_header] = token
        if control and self.control_token is not None:
            extra[CONTROL_HEADER] = self.control_token
        request = Request(
            self.base_url + path,
            method=method,
            headers=extra,
            data=json.dumps(body).encode() if body is not None else None,
        )
        try:
            response = urlopen(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            return Reply(response.status, json.loads(raw) if raw else None, dict(response.headers))

    def seed(self, fixture: dict) -> dict:
        reply = self.request("POST", "/_doubleagent/seed", fixture, control=True)
        if not 200 <= reply.status < 300:
            raise AssertionError(f"seed failed (HTTP {reply.status})")
        for field in ("run_id", "run_token"):
            if not isinstance(reply.data.get(field), str) or not reply.data[field]:
                raise AssertionError(f"seed did not return a nonempty {field}")
        return reply.data

    def reset(self, run_id: str) -> Reply:
        return self.request("POST", "/_doubleagent/reset", {"run_id": run_id}, control=True)


class ProtocolContract:
    """Mix into unittest.TestCase. Configure a real read, write and rejected write.

    The rejected write must exercise the fake's ordinary vendor validation. For
    HTTP-200 logical errors, override assert_rejected. No live vendor calls or
    model credentials are needed. See the generated contracts/test_protocol.py.
    """

    client: Client
    fixture: dict
    read_path: str
    write_path: str
    write_method = "PUT"
    write_body: dict
    rejected_body: dict

    def new_run(self):
        run = self.client.seed(self.fixture)
        self.addCleanup(self.client.reset, run["run_id"])
        return run

    def read(self, token):
        reply = self.client.request("GET", self.read_path, token=token)
        self.assertEqual(reply.status, 200)
        return reply.data

    def write(self, token, body):
        return self.client.request(self.write_method, self.write_path, body, token=token)

    def assert_rejected(self, reply):
        self.assertGreaterEqual(reply.status, 400)

    def test_isolated_runs(self):
        first, second = self.new_run(), self.new_run()
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertNotEqual(first["run_token"], second["run_token"])
        before = self.read(second["run_token"])
        self.assertEqual(self.read(first["run_token"]), before)
        reply = self.write(first["run_token"], self.write_body)
        self.assertTrue(200 <= reply.status < 300)
        self.assertNotEqual(self.read(first["run_token"]), before)
        self.assertEqual(self.read(second["run_token"]), before)

    def test_rejected_write_rolls_back(self):
        run = self.new_run()
        before = self.read(run["run_token"])
        self.assert_rejected(self.write(run["run_token"], self.rejected_body))
        self.assertEqual(self.read(run["run_token"]), before)

    def test_run_credentials_and_reset(self):
        first, second = self.new_run(), self.new_run()
        before = self.read(second["run_token"])
        for token in (None, "wrong-token", self.client.control_token):
            reply = self.client.request("GET", self.read_path, token=token)
            self.assertEqual(reply.status, 401)
        reset = self.client.request(
            "POST",
            "/_doubleagent/reset",
            {"run_id": first["run_id"]},
            headers={CONTROL_HEADER: first["run_token"]},
        )
        if self.client.control_token:
            self.assertEqual(reset.status, 401)
        self.assertTrue(200 <= self.client.reset(first["run_id"]).status < 300)
        self.assertTrue(200 <= self.client.reset(first["run_id"]).status < 300)
        self.assertEqual(
            self.client.request("GET", self.read_path, token=first["run_token"]).status, 401
        )
        self.assertEqual(self.read(second["run_token"]), before)

    def test_control_authentication(self):
        for path, method in (
            ("health", "GET"),
            ("seed", "POST"),
            ("reset", "POST"),
            ("unknown", "GET"),
        ):
            reply = self.client.request(
                method, "/_doubleagent/" + path, headers={CONTROL_HEADER: "wrong-control"}
            )
            if self.client.control_token:
                self.assertEqual(reply.status, 401)
            else:
                # Local mode deliberately permits unauthenticated control.
                self.assertNotEqual(reply.status, 401)
