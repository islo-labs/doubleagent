"""SDK checks use only the installed package and a generated toy service."""

import copy
import http.client
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from doubleagent_sdk import BadRequest, Gap, Reply, Router, Server, Service
from doubleagent_sdk.__main__ import scaffold
from doubleagent_sdk.server import (
    CONTROL_HEADER,
    RUN_HEADER,
    header_name,
    origin,
    serve,
)
from doubleagent_sdk.testing import Client, ProtocolContract


@contextmanager
def running(service, **kwargs):
    with Server(("127.0.0.1", 0), service, **kwargs) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield (
                server,
                Client(
                    f"http://127.0.0.1:{server.server_port}",
                    control_token=kwargs.get("control_token"),
                    run_token_header=kwargs.get("run_token_header", RUN_HEADER),
                ),
            )
        finally:
            server.shutdown()
            thread.join()


def load_toy(directory):
    scaffold(directory, "toy")
    spec = importlib.util.spec_from_file_location("toy", directory / "server/main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.service


class TestToy(ProtocolContract, unittest.TestCase):
    fixture = {"items": {"example": "before"}}
    read_path = write_path = "/items/example"
    write_body = {"value": "after"}
    rejected_body = {"value": ""}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = load_toy(Path(temp.name) / "toy")
        self.context = running(
            self.service,
            control_token="test-control",
            run_token_header="X-Test-Run",
            base_url="https://fake.example.test/",
        )
        self.server, self.client = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)

    def test_base_url_and_unsupported_route(self):
        run = self.new_run()
        self.assertEqual(
            self.read(run["run_token"])["url"], "https://fake.example.test/items/example"
        )
        self.assertEqual(
            self.client.request("GET", "/unsupported", token=run["run_token"]).status, 404
        )

    def test_fixture_copy_and_invalid_seed(self):
        fixture = copy.deepcopy(self.fixture)
        run = self.server.store.seed(fixture)
        fixture["items"]["example"] = "caller mutation"
        self.assertEqual(self.read(run.token)["value"], "before")
        self.write(run.token, self.write_body)
        self.assertEqual(fixture["items"]["example"], "caller mutation")
        count = len(self.server.store.runs)
        reply = self.client.request("POST", "/_doubleagent/seed", {"items": []}, control=True)
        self.assertEqual(reply.status, 422)
        self.assertEqual(len(self.server.store.runs), count)
        self.assertEqual(self.read(run.token)["value"], "after")

    def test_reset_requires_id(self):
        run = self.new_run()
        for body in ({}, {"run_id": ""}, {"run_id": 1}, {"run_id": []}):
            self.assertEqual(
                self.client.request("POST", "/_doubleagent/reset", body, control=True).status, 400
            )
            self.read(run["run_token"])

    def raw(self, method, path, headers, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.putrequest(method, path)
            for name, value in headers:
                connection.putheader(name, value)
            if body is not None:
                connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_header_credentials_are_authoritative(self):
        run = self.new_run()
        for headers in (
            [("Authorization", "Bearer " + run["run_token"])],
            [(RUN_HEADER, run["run_token"])],
            [("X-Test-Run", "")],
            [("X-Test-Run", run["run_token"]), ("x-test-run", run["run_token"])],
            [("X-Test-Run", "wrong"), ("Authorization", "Bearer " + run["run_token"])],
        ):
            status, body = self.raw("GET", self.read_path, headers)
            self.assertEqual(status, 401)
            self.assertNotIn(run["run_token"].encode(), body)
        status, _ = self.raw(
            "GET",
            self.read_path,
            [
                ("x-test-run", run["run_token"]),
                ("Authorization", "vendor-token"),
                ("X-Original-Host", "untrusted.example"),
            ],
        )
        self.assertEqual(status, 200)
        for headers in (
            [],
            [(CONTROL_HEADER, "")],
            [(CONTROL_HEADER, run["run_token"])],
            [(CONTROL_HEADER, "test-control"), (CONTROL_HEADER.lower(), "test-control")],
            [(CONTROL_HEADER, "wrong"), ("Authorization", "Bearer test-control")],
        ):
            status, _ = self.raw("GET", "/_doubleagent/health", headers)
            self.assertEqual(status, 401)
        # Authentication also precedes rejection of an unknown HTTP method.
        status, _ = self.raw("PROPFIND", "/_doubleagent/unknown", [])
        self.assertEqual(status, 401)

    def test_failed_reply_exception_and_serialization_roll_back(self):
        run = self.new_run()
        for name, result in (
            ("status", Reply(409, {"message": "conflict"})),
            ("exception", RuntimeError("private detail")),
            ("gap", Gap("not supported")),
            ("serialization", Reply(data={"not-json": object()})),
        ):

            def failing(state, request, params, result=result):
                state.world["items"]["example"] = "leaked"
                if isinstance(result, Exception):
                    raise result
                return result

            self.service.route("POST", "/" + name)(failing)
            response = self.client.request("POST", "/" + name, token=run["run_token"])
            self.assertGreaterEqual(response.status, 400)
            self.assertNotIn("private detail", json.dumps(response.data))
            self.assertEqual(self.read(run["run_token"])["value"], "before")

    def test_chunked_request(self):
        run = self.new_run()
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(
                "PUT",
                self.write_path,
                body=iter([b'{"value":', b'"chunked"}']),
                headers={"X-Test-Run": run["run_token"]},
                encode_chunked=True,
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
        finally:
            connection.close()
        self.assertEqual(self.read(run["run_token"])["value"], "chunked")

    def test_bad_json_does_not_change_state(self):
        run = self.new_run()
        status, _ = self.raw("PUT", self.write_path, [("X-Test-Run", run["run_token"])], b"{bad")
        self.assertEqual(status, 400)
        self.assertEqual(self.read(run["run_token"])["value"], "before")

    def test_reset_waits_for_inflight_write(self):
        started, release, resetting = threading.Event(), threading.Event(), threading.Event()
        run = self.new_run()
        state = self.server.store.authenticate(run["run_token"])

        @self.service.route("PUT", "/slow")
        def slow(state, request, params):
            started.set()
            if not release.wait(5):
                raise RuntimeError("test write timed out")
            state.world["items"]["example"] = "written"
            return Reply(data={"ok": True})

        def reset():
            resetting.set()
            return self.client.reset(run["run_id"])

        with ThreadPoolExecutor(2) as pool:
            write = pool.submit(self.client.request, "PUT", "/slow", token=run["run_token"])
            self.assertTrue(started.wait(5))
            reset_result = pool.submit(reset)
            self.assertTrue(resetting.wait(5))
            try:
                with self.assertRaises(FutureTimeoutError):
                    reset_result.result(timeout=0.1)
            finally:
                release.set()
            self.assertEqual(write.result(timeout=5).status, 200)
            self.assertEqual(reset_result.result(timeout=5).status, 200)
        self.assertTrue(state.closed)
        self.assertFalse(state.directory.exists())
        self.assertEqual(
            self.client.request("GET", self.read_path, token=run["run_token"]).status, 401
        )


class TestCore(unittest.TestCase):
    def test_route_specificity_and_parameters(self):
        router = Router()
        paths = ("/{tail:path}", "/items/{key}", "/items/{key:int}", "/items/shared", "/items/a.b")
        for path in paths:
            router.route("GET", path)(lambda *args: Reply())
        for path, template, params in (
            ("/items/shared", "/items/shared", {}),
            ("/items/42", "/items/{key:int}", {"key": "42"}),
            ("/items/a%20b/", "/items/{key}", {"key": "a b"}),
            ("/items/a.b", "/items/a.b", {}),
            ("/items/axb", "/items/{key}", {"key": "axb"}),
            ("/several/segments/here", "/{tail:path}", {"tail": "several/segments/here"}),
        ):
            route, found = router.match("GET", path)
            self.assertEqual((route.template, found), (template, params))
        self.assertIsNone(router.match("POST", "/items/shared"))
        self.assertIsNone(Router().match("GET", "/items/shared"))

    def test_logical_rejection_and_resource_hooks(self):
        class Files(Service):
            def seed(self, run):
                (run.directory / "value").write_text("before")

            def snapshot(self, run):
                return super().snapshot(run), (run.directory / "value").read_text()

            def restore(self, run, snapshot):
                world, value = snapshot
                super().restore(run, world)
                (run.directory / "value").write_text(value)

            def ok(self, run, reply):
                return super().ok(run, reply) and "errors" not in reply.data

        service = Files()

        @service.route("POST", "/graphql")
        def rejected(run, request, params):
            run.world["changed"] = True
            (run.directory / "value").write_text("after")
            return Reply(data={"errors": ["rejected"]})

        with running(service) as (server, client):
            run = server.store.seed({})
            reply = client.request("POST", "/graphql", token=run.token)
            self.assertEqual(reply.status, 200)
            self.assertEqual(run.world, {})
            self.assertEqual((run.directory / "value").read_text(), "before")

    def test_failed_initialization_is_not_published(self):
        class Invalid(Service):
            def seed(self, run):
                self.directory = run.directory
                raise BadRequest("invalid fixture")

        service = Invalid()
        with running(service) as (server, client):
            self.assertEqual(
                client.request("POST", "/_doubleagent/seed", {}, control=True).status, 422
            )
            self.assertEqual(server.store.runs, {})
            self.assertFalse(service.directory.exists())

    def test_github_prefix(self):
        service = Service(github_rest=True)

        @service.route("GET", "/repos/{owner}/{repo}")
        def read(run, request, params):
            return Reply(data={"params": params, "query": request.query})

        with running(service) as (_, client):
            run = client.seed({})
            replies = [
                client.request("GET", path + "?q=1&q=2", token=run["run_token"])
                for path in ("/repos/acme/widgets", "/api/v3/repos/acme/widgets")
            ]
            self.assertEqual(replies[0].status, 200)
            self.assertEqual(replies[0].data, replies[1].data)
            self.assertEqual(
                client.request(
                    "GET", "/api/v3/api/v3/repos/acme/widgets", token=run["run_token"]
                ).status,
                404,
            )

    def test_local_control_is_optional(self):
        with running(Service()) as (_, client):
            self.assertEqual(client.request("GET", "/_doubleagent/health").status, 200)
            self.assertIn("run_token", client.seed({}))

    def test_configuration_rejects_invalid_values(self):
        for value in (
            "Authorization",
            "Host",
            "X-Original-Host",
            CONTROL_HEADER,
            "Transfer-Encoding",
            "Content-Length",
            "Connection",
            "bad header",
            "",
            "x\r\ny",
        ):
            with self.subTest(header=value), self.assertRaises(ValueError):
                header_name(value)
        for value in (
            "ftp://example.test",
            "https://user:pass@example.test",
            "https://example.test/path",
            "https://example.test?q=1",
            "https://example.test#x",
            "https://example.test:bad",
            "https://example.test:99999",
            "https://",
            "https://example.test\n",
        ):
            with self.subTest(origin=value), self.assertRaises(ValueError):
                origin(value)
        self.assertEqual(origin("https://example.test:443/"), "https://example.test:443")
        with self.assertRaises(ValueError):
            Server(("127.0.0.1", 0), Service(), hosted=True)
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as exc:
            serve(Service(), ["--hosted", "--base-url", "https://example.test"])
        self.assertEqual(exc.exception.code, 2)

    def test_launcher_settings_come_from_the_environment(self):
        # `doubleagent start` cannot add flags to a service's own command, so it sets variables.
        seen = {}

        def fake_server(address, service, **kwargs):
            seen.update(address=address, **kwargs)
            raise ValueError("stop here")

        env = {
            "DA_HOST": "127.0.0.1",
            "PORT": "9123",
            "DA_BASE_URL": "https://fake.example.test",
            "DA_HOSTED": "true",
            "DA_CONTROL_TOKEN": "secret",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("doubleagent_sdk.server.Server", fake_server),
            self.assertRaises(SystemExit),
        ):
            serve(Service(), [])
        self.assertEqual(seen["address"], ("127.0.0.1", 9123))
        self.assertEqual(seen["base_url"], "https://fake.example.test")
        self.assertTrue(seen["hosted"])
        self.assertEqual(seen["control_token"], "secret")

        # A flag still wins over the environment, and nothing set means the old defaults.
        seen.clear()
        with (
            patch.dict(os.environ, env, clear=True),
            patch("doubleagent_sdk.server.Server", fake_server),
            self.assertRaises(SystemExit),
        ):
            serve(Service(), ["--host", "0.0.0.0", "--base-url", "https://other.example.test"])
        self.assertEqual(seen["address"], ("0.0.0.0", 9123))
        self.assertEqual(seen["base_url"], "https://other.example.test")
        seen.clear()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("doubleagent_sdk.server.Server", fake_server),
            self.assertRaises(SystemExit),
        ):
            serve(Service(), [])
        self.assertEqual(seen["address"], ("0.0.0.0", 8080))
        self.assertIsNone(seen["base_url"])
        self.assertFalse(seen["hosted"])

    def test_packaged_generator_and_contracts(self):
        # Exercise the installed module and generated main.py as a subprocess.
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "toy"
            subprocess.run(
                [sys.executable, "-m", "doubleagent_sdk", "new", str(target), "--name", "toy"],
                cwd=temp,
                check=True,
            )
            self.assertTrue((target / "fixtures/example.json").exists())
            with self.assertRaises(FileExistsError):
                scaffold(target, "toy")
            with running(load_toy(Path(temp) / "other"), control_token="contract-control") as (
                _,
                client,
            ):
                env = os.environ | {
                    "DOUBLEAGENT_TOY_URL": client.base_url,
                    "DA_CONTROL_TOKEN": "contract-control",
                }
                result = subprocess.run(
                    [sys.executable, "-m", "unittest", "discover", "-s", "contracts", "-v"],
                    cwd=target,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Ran 4 tests", result.stderr)
            result = subprocess.run(
                [sys.executable, str(target / "server/main.py"), "--hosted"],
                env={k: v for k, v in os.environ.items() if k != "DA_CONTROL_TOKEN"},
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
