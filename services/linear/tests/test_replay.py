"""Replay the eval chat client's recorded Linear requests without an eval dependency."""

import json
from pathlib import Path

from tests.helpers import raw, seed


def test_chat_item_request_log_replies_are_unchanged(server, http):
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/chat-replay.json").read_text())
    # Use the same explicit advertised origin; ephemeral listen ports must not
    # change URLs in a comparison of the two HTTP implementations.
    server.store.base_url = fixture["base_url"]
    seeded = seed(http, fixture["world"])
    for call in fixture["calls"]:
        request = call["request"]
        status, reply, _ = raw(
            http,
            request["path"],
            seeded["run_token"],
            request["body"],
            method=request["method"],
            headers={"X-Original-Host": "api.linear.app"},
        )
        assert (status, reply) == (call["status"], call["response"])
