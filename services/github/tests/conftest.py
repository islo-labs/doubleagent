import copy
import fcntl
import json
import os
import shutil
import sys

import pytest

import tests
from doubleagent.github.fixtures import build
from scripts import testing
from scripts.testing import Store, running_server
from tests.helpers import REPO, commit_edit

# Preserve the eval test modules' imports without shipping their old core.
sys.modules["doubleagent.tests"] = tests
sys.modules["doubleagent.server"] = testing


@pytest.fixture(scope="session")
def world_template(tmp_path_factory):
    """The GitHub fixture world, built once (real git repos cost seconds). Never handed to a test: each gets a copy.

    Under xdist the workers share one build, made under a lock in the run's base temp directory (unique to this pytest run, so a stale
    template from an earlier checkout is never reused). A serial run builds its own."""
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        root = tmp_path_factory.mktemp("world-template")
        return root, build(root)
    shared = tmp_path_factory.getbasetemp().parent
    root = shared / "world-template"
    with open(shared / "world-template.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not root.exists():
            staging = shared / f"world-template-{os.getpid()}"
            build(staging)
            staging.rename(root)
    return root, json.loads((root / "world.json").read_text())


@pytest.fixture
def world(tmp_path, world_template):
    """The GitHub fixture world for one test: a copy of the session template's files in `tmp_path` (where the test's store roots), and its own dict.

    `build()` is deterministic and holds no absolute path (the world names objects by digest, the bare repo is a plain clone), so a copy
    equals a fresh build and a test that mutates its world, repos or objects cannot touch another test's."""
    root, template = world_template
    shutil.copytree(root, tmp_path, symlinks=True, dirs_exist_ok=True)
    return copy.deepcopy(template)


@pytest.fixture
def store(tmp_path):
    """A store rooted in `tmp_path`. It does not build the GitHub world: a test that seeds GitHub asks for `world`, which fills the same root."""
    store = Store(control_token="control", root=tmp_path, object_root=tmp_path / "objects", git_root=tmp_path / "git")
    yield store
    for run_id in list(store.runs):
        store.reset(run_id)


@pytest.fixture
def run(store, world):
    return store.seed(world)


@pytest.fixture
def http(store):
    with running_server(store) as url:
        yield url


@pytest.fixture
def tls(tmp_path):
    import subprocess

    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


@pytest.fixture
def https(store, tls):
    with running_server(store, *tls) as url:
        yield url


@pytest.fixture
def diverged(run):
    """PR 7 now proposes a README change from a branch cut earlier, while main moved on (guide.txt changed)."""
    repo = run.repos[REPO]
    old_main = run.git(REPO, "rev-parse", "refs/heads/main").decode().strip()
    side = commit_edit(run, old_main, "README.md", "# Widgets\nMore.\n", "Describe widgets")
    side2 = commit_edit(run, side, "README.md", "# Widgets\nMore.\nEven more.\n", "Describe widgets further")
    main = commit_edit(run, old_main, "guide.txt", "Widget guide v2\n", "Update guide")
    run.git(REPO, "update-ref", "refs/heads/docs", side2)
    run.git(REPO, "update-ref", "refs/heads/main", main)
    repo["git"]["refs"].update({"refs/heads/docs": side2, "refs/heads/main": main})
    pull = repo["pulls"]["7"]
    pull["head"] = {**pull["head"], "ref": "docs", "sha": side2}
    pull["base"] = {**pull["base"], "sha": main}
    return {"old_main": old_main, "side": side, "side2": side2, "main": main}
