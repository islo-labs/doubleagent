"""S4: bounded run discovery (`islo factory line-run list --paged/--total/--cursor/--q/--sort/--line/--status`). Read-only.

The tests find a run through the CLI and search for it, so they hold on any world. Pages are walked the way the CLI walks them (the
`cursor` it prints), and a walk is bounded, because a real tenant holds more runs than a test should read.
"""

import pytest

from contract.islo_chat.conftest import api_error, cli_error, live_grounded

pytestmark = live_grounded

SORT_FIELDS = "['created_at', 'started_at', 'completed_at', 'stopped_at', 'asked_at']"


def page(target, *args, scoped=True):
    return target.ok("factory", "line-run", "list", "--paged", *args, "-o", "json", factory=scoped)


@pytest.mark.parametrize("scoped", [True, False], ids=["factory", "tenant"])
def test_s4_a_page_lists_only_runs_of_lines_and_total_comes_only_when_asked(target, scoped):
    first = page(target, "--limit", "5", "--sort", "-created_at", scoped=scoped)
    assert set(first) == {"items", "cursor"} and first["items"]
    assert all(item["line_name"] for item in first["items"]), "a run with no line (a tenant chat) is never listed"
    counted = page(target, "--limit", "5", "--sort", "-created_at", "--total", scoped=scoped)
    assert isinstance(counted["total"], int) and counted["total"] >= len(counted["items"])


def test_s4_a_cursor_continues_with_the_same_filters_and_order(target):
    line = page(target, "--limit", "1", "--sort", "-created_at")["items"][0]["line_name"]
    seen, cursor, stamps = [], None, []
    for _ in range(3):
        args = ["--line", line, "--limit", "1", "--sort", "-created_at"] + (["--cursor", cursor] if cursor else [])
        got = page(target, *args)
        assert all(item["line_name"] == line for item in got["items"])
        seen += [item["id"] for item in got["items"]]
        stamps += [item["created_at"] for item in got["items"]]
        cursor = got["cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)), "a continuation repeats no run"
    assert stamps == sorted(stamps, reverse=True)


def test_s4_a_search_finds_a_run_by_its_id_and_every_q_must_match(target):
    run = page(target, "--limit", "1", "--sort", "-created_at")["items"][0]
    found = page(target, "--q", run["id"][:8].upper(), "--limit", "20", "--sort", "-created_at")
    assert run["id"] in {item["id"] for item in found["items"]}
    exact = page(target, "--line", run["line_name"], "--q", run["id"], "--limit", "20")
    assert [item["id"] for item in exact["items"]] == [run["id"]] and exact["cursor"] is None, "the last page has a null cursor"
    both = page(target, "--q", run["id"], "--q", "da-contract-no-such-phrase", "--limit", "20")
    assert both == {"items": [], "cursor": None}


def test_s4_a_status_filter_keeps_failed_runs(target):
    failed = page(target, "--status", "failed", "--limit", "5", "--sort", "-created_at")
    assert failed["items"] and all(item["status"] == "failed" for item in failed["items"])


def test_s4_an_unknown_sort_is_a_400_and_asked_at_is_allowed(target):
    body = cli_error(target.islo("factory", "line-run", "list", "--paged", "--sort", "-bogus", "-o", "json"))
    assert (body["code"], body["hint"]) == ("INVALID_INPUT", f"Invalid sort field: 'bogus'. Allowed: {SORT_FIELDS}")
    factory = target.ok("factory", "current", "-o", "json")["factory"]["id"]
    status, body = api_error(target.islo("api", "--include", f"/factories/{factory}/line-runs?sort=-bogus"))
    assert (status, body["code"]) == (400, "INVALID_INPUT")
    assert set(page(target, "--sort", "-asked_at", "--limit", "2")) == {"items", "cursor"}


def test_s4_a_cursor_is_bound_to_its_sort(target):
    cursor = page(target, "--limit", "1", "--sort", "-created_at")["cursor"]
    assert cursor, "the first page of one run has a cursor"
    body = cli_error(target.islo("factory", "line-run", "list", "--paged", "--limit", "1", "--sort", "-started_at", "--cursor", cursor, "-o", "json"))
    assert body["code"] == "INVALID_INPUT"
