"""Targets for the tenant-chat contract tests (ISL-2882): the real `islo` CLI against the real control plane, or against the standalone fake.

    DA_CONTRACT_TARGET=fake uv run --frozen python -m pytest contract/islo_chat -q
    DA_CONTRACT_TARGET=real uv run --frozen python -m pytest contract/islo_chat -q

Every test runs the real CLI (`ISLO_BIN`, else `islo` on PATH) and is the same for both targets. It finds what it needs through the CLI,
so it holds on the synthetic world and on a real tenant. `real` uses the sandbox's ambient Islo identity and its Factory (`ISLO_FACTORY`);
this file never reads, prints or passes a credential. A missing CLI, an unset target or an unreachable service fails; nothing is skipped.

Writes (questions, ask, start) never reach the real tenant by default. On `real`, a write test fails closed with `WRITE_NOT_APPROVED` unless
`DA_CONTRACT_WRITE_APPROVAL` names an approval and `DA_CONTRACT_CHAT_RUN` / `DA_CONTRACT_OPEN_RUN` / `DA_CONTRACT_LINE` name scratch
objects. These tests live outside `testpaths` because CI has no `islo` binary; they are not part of `make check`.

Each test carries how its expectations were grounded. `live` tests passed against the real control plane. `source` tests were accepted
by the run's owner as grounded on the pinned web-api source (`WEB_API_REF`) because no client path can create their fixture from a sandbox
(a tenant chat, a held running run, a cancelled run); on `real` they still fail closed without an approved scratch object, never skip.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field

import pytest

from islo.fixtures import build, run_id
from scripts.testing import gateway, running_server
from tests.test_islo_chat import CANCELLED_CHAT, CHAT, chat_run

# What a write test may touch, and on `real` the variable that names the approved scratch object.
SCRATCH = {
    "chat_run": "DA_CONTRACT_CHAT_RUN",  # a running tenant chat (no line), whose manager may ask
    "cancelled_chat": "DA_CONTRACT_CANCELLED_CHAT",
    "open_run": "DA_CONTRACT_OPEN_RUN",  # a running run of a line
    "cancelled_run": "DA_CONTRACT_CANCELLED_RUN",
    "line": "DA_CONTRACT_LINE",  # a line to start, with one required string param
    "line_param": "DA_CONTRACT_LINE_PARAM",
}
WEB_API_REF = "331561f4c685437343f339a6d0ab74db67b89b85"


def source_grounded(*refs: str):
    """Grounded on web-api at `WEB_API_REF`, not live: `refs` are `path:function` citations into that commit."""
    return pytest.mark.grounding("source", ref=WEB_API_REF, cites=refs)


live_grounded = pytest.mark.grounding("live")


def pytest_configure(config):
    config.addinivalue_line("markers", "grounding(kind, ref=None, cites=()): how a contract test's expectations were grounded (live or source)")
    config.addinivalue_line("markers", "grounding_live: grounding is live (select with -m grounding_live)")
    config.addinivalue_line("markers", "grounding_source: grounding is the pinned web-api source (select with -m grounding_source)")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    """Every test declares its grounding; `-m grounding_live` / `-m grounding_source` select by it."""
    for item in items:
        marker = item.get_closest_marker("grounding")
        assert marker and marker.args[0] in ("live", "source"), f"{item.nodeid} declares no grounding"
        item.add_marker(f"grounding_{marker.args[0]}")


WRITE_NOT_APPROVED = "WRITE_NOT_APPROVED: live write grounding needs a per-run approval naming a scratch account, scenarios and cleanup"


@dataclass(repr=False)
class Result:
    code: int
    stdout: str
    stderr: str

    def json(self):
        return json.loads(self.stdout)


@dataclass
class Target:
    kind: str
    env: dict = field(repr=False)  # holds the ambient credential on `real`: never printed
    binary: str
    factory: str = field(repr=False)
    writes: dict = field(default_factory=dict, repr=False)

    def islo(self, *args: str, factory: bool = True, stdin: str | None = None, timeout: int = 120) -> Result:
        env = dict(self.env)
        if factory:
            env["ISLO_FACTORY"] = self.factory
        else:
            env.pop("ISLO_FACTORY", None)
        done = subprocess.run([self.binary, *args], env=env, input=stdin, capture_output=True, text=True, timeout=timeout)
        return Result(done.returncode, done.stdout, done.stderr)

    def ok(self, *args: str, **kwargs):
        result = self.islo(*args, **kwargs)
        assert result.code == 0, f"islo {args[:4]} exited {result.code}: {result.stderr.strip()[:300]}"
        return result.json() if "json" in args or args[0] == "api" else result.stdout

    def factory_id(self) -> str:
        return self.ok("factory", "current", "-o", "json")["factory"]["id"]

    def run(self, run: str) -> dict:
        """A run's detail through `islo api` (the CLI's `status` cannot parse a run with no line, so a chat is read raw)."""
        return self.ok("api", f"/factories/{self.factory_id()}/line-runs/{run}")

    def events(self, run: str) -> list:
        got = self.ok("factory", "line-run", "events", run, "-o", "json")
        return got["items"] if isinstance(got, dict) else got

    def write(self, name: str) -> str:
        """A scratch object a write test may use. On `real` it exists only with an approval; otherwise the test fails closed."""
        if name not in self.writes:
            pytest.fail(WRITE_NOT_APPROVED)
        return self.writes[name]


def chat_world() -> dict:
    world = build()
    world["line_runs"] += [chat_run(CHAT, "running"), chat_run(CANCELLED_CHAT, "cancelled")]
    return world


def binary() -> str:
    found = os.environ.get("ISLO_BIN") or shutil.which("islo")
    if not found:
        pytest.fail("no islo CLI: set ISLO_BIN or put islo on PATH")
    return found


@pytest.fixture(scope="session")
def target_kind() -> str:
    kind = os.environ.get("DA_CONTRACT_TARGET")
    if kind not in ("fake", "real"):
        pytest.fail("set DA_CONTRACT_TARGET to fake or real")
    return kind


@pytest.fixture
def target(target_kind, tmp_path):
    """A fresh target per test. On `fake` each test gets its own seeded run, so a write in one test is never seen by another."""
    islo = binary()
    if target_kind == "real":
        env = {**os.environ, "ISLO_NO_AUTO_UPDATE": "1"}
        env.pop("ISLO_OUTPUT_FORMAT", None)
        factory = os.environ.get("ISLO_FACTORY") or pytest.fail("real target: ISLO_FACTORY is not set")
        writes = {}
        if os.environ.get("DA_CONTRACT_WRITE_APPROVAL"):
            for name, var in SCRATCH.items():
                if os.environ.get(var):
                    writes[name] = os.environ[var]
        yield Target("real", env, islo, factory, writes)
        return
    world = chat_world()
    with running_server() as server:
        run = server.store.seed({**copy.deepcopy(world), "questions_actor": "manager"})
        with gateway(server, run.token) as url:
            home = tmp_path / "home"
            home.mkdir()
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(home),
                "ISLO_CONTROL_URL": url,
                "ISLO_API_KEY": run.token,
                "ISLO_NO_AUTO_UPDATE": "1",
            }
            writes = {
                "chat_run": CHAT,
                "cancelled_chat": CANCELLED_CHAT,
                "open_run": run_id(world, "0101"),
                "cancelled_run": run_id(world, "0601"),
                "line": "review",
                "line_param": "pr_url",
            }
            yield Target("fake", env, islo, "widgets", writes)


def cli_error(result: Result) -> dict:
    """A failed `-o json` command: the CLI exits nonzero and prints web-api's error body `{code, message, hint?, request_id}` on stdout."""
    assert result.code != 0, "expected a failing command"
    try:
        body = json.loads(result.stdout)
    except ValueError:
        raise AssertionError(f"no JSON error body; stderr: {result.stderr.strip()[:300]}") from None
    assert {"code", "message"} <= set(body), sorted(body)
    return body


def api_error(result: Result) -> tuple[int, dict]:
    """A failed `islo api --include` call: the status line and the JSON body, both printed on stderr."""
    assert result.code != 0, "expected a failing command"
    status = next((int(line.split()[1]) for line in result.stderr.splitlines() if line.startswith("HTTP/")), None)
    assert status is not None, f"no status line: {result.stderr.strip()[:300]}"
    last = result.stderr.strip().splitlines()[-1]
    try:
        body = json.loads(last[last.index("{") :])
    except ValueError:
        raise AssertionError(f"no JSON body: {last[:300]}") from None
    return status, body
