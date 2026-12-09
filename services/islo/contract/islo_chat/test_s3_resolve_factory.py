"""S3: resolve the Factory a run link names, by key and by id (`islo factory current --factory X -o json`). Read-only."""

from contract.islo_chat.conftest import api_error, cli_error, live_grounded

pytestmark = live_grounded

MISSING_KEY = "da-contract-no-such-factory"
MISSING_ID = "00000000-0000-4000-8000-00000000dead"


def test_s3_a_factory_resolves_to_the_same_object_by_key_and_by_id(target):
    by_env = target.ok("factory", "current", "-o", "json")
    factory = by_env["factory"]
    assert {"id", "key", "name", "status", "created_at", "updated_at"} <= set(factory)
    by_key = target.ok("factory", "current", "--factory", factory["key"], "-o", "json", factory=False)
    by_id = target.ok("factory", "current", "--factory", factory["id"], "-o", "json", factory=False)
    assert by_key["factory"] == by_id["factory"] == factory
    assert by_key["source"] and by_id["source"]


def test_s3_the_factory_is_one_of_the_listed_factories(target):
    factory = target.ok("factory", "current", "-o", "json")["factory"]
    listed = target.ok("factory", "list", "-o", "json")
    items = listed["items"] if isinstance(listed, dict) else listed
    assert factory["id"] in {f["id"] for f in items}


def test_s3_an_unknown_factory_by_key_or_id_is_a_404(target):
    for missing in (MISSING_KEY, MISSING_ID):
        assert cli_error(target.islo("factory", "current", "--factory", missing, "-o", "json", factory=False))["code"] == "RESOURCE_NOT_FOUND"
        status, body = api_error(target.islo("api", "--include", f"/factories/{missing}", factory=False))
        assert (status, body["code"], body["message"]) == (404, "RESOURCE_NOT_FOUND", "Requested resource not found")
