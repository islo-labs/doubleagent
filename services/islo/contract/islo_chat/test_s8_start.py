"""S8: start a Line for a PR no run owns (`islo factory line run L --param K=V --name N`), then find it. A write.

On `real` this needs an approved scratch line; without one the tests fail closed (WRITE_NOT_APPROVED).
"""

from contract.islo_chat.conftest import cli_error, live_grounded

pytestmark = live_grounded

PR = "https://github.com/acme/widgets/pull/7"
NAME = "Review acme/widgets#7"


def named(target, name):
    return target.ok("factory", "line-run", "list", "--paged", "--q", name, "--limit", "20", "-o", "json")["items"]


def test_s8_a_started_run_keeps_its_name_and_is_found_by_status_and_search(target):
    line, param = target.write("line"), target.write("line_param")
    result = target.islo("factory", "line", "run", line, "--param", f"{param}={PR}", "--name", NAME, "-o", "json")
    assert result.code == 0, result.stderr.strip()[:300]
    started = result.json()
    assert started["name"] == NAME and started["status"] in ("pending", "running")
    detail = target.ok("factory", "line-run", "status", started["id"], "-o", "json")
    assert (detail["id"], detail["line_name"], detail["name"]) == (started["id"], line, NAME)
    assert started["id"] in {item["id"] for item in named(target, NAME)}


def test_s8_a_rejected_start_creates_nothing(target):
    line, param = target.write("line"), target.write("line_param")
    marker = "da-contract-rejected-start"
    for args, code in (
        ([line], "VALIDATION_ERROR"),
        ([line, "--param", f"{param}={PR}", "--param", "bogus=x"], "VALIDATION_ERROR"),
        (["da-contract-no-such-line", "--param", f"{param}={PR}"], "RESOURCE_NOT_FOUND"),
    ):
        assert cli_error(target.islo("factory", "line", "run", *args, "--name", marker, "-o", "json"))["code"] == code, args
    assert named(target, marker) == []
