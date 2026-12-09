"""Reusable SDK contracts against the service started by the registry CLI."""

import json
import os
import unittest
from importlib.resources import files

from doubleagent_sdk.testing import Client, ProtocolContract


class TestGitHub(ProtocolContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = Client(os.environ["DOUBLEAGENT_GITHUB_URL"], control_token=os.environ.get("DA_CONTROL_TOKEN"))
        cls.fixture = json.loads(files("doubleagent.github.fixtures").joinpath("widgets.json").read_text())
        # These API contracts need only sparse collections, not fixture git
        # placeholders or a server-side shared history store.
        for repo in cls.fixture["repos"].values():
            repo.pop("git", None)
        cls.read_path = "/repos/acme/widgets/issues/7/comments"
        cls.write_path = cls.read_path
        cls.write_method = "POST"
        cls.write_body = {"body": "SDK contract write"}
        cls.rejected_body = {"body": ""}
