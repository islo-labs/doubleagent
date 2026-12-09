"""Run the public GitHub key/type contracts against the invented fixture world."""

import importlib.util
import json
from pathlib import Path

from doubleagent.github import rest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("record_contract", HERE.parent / "scripts" / "record_contract.py")
recorder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recorder)


def test_public_read_only_github_response_contracts(run):
    recorded = json.loads((HERE / "contracts" / "github-rest.json").read_text())
    pull = run.repos["acme/widgets"]["pulls"]["7"]
    context = {"head": pull["head"]["sha"], "base": pull["base"]["sha"]}
    for contract in recorded["contracts"]:
        path = "/repos/acme/widgets" + contract["local"].format(**context)
        response = rest.serve(run, "GET", path, {}, {}, {})
        assert response.status == 200, contract["name"]
        selected = recorder.select(response.data, contract["select"])
        actual = recorder.skeleton(selected, contract["fields"])
        assert actual == contract["skeleton"], contract["name"]
