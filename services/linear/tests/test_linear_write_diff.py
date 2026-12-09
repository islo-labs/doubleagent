import json
import uuid

import pytest
from graphql import GraphQLSyntaxError

from scripts import linear_write_diff as w

KEY = "lin_api_SECRETSECRETSECRET"
TEAM = str(uuid.uuid4())
VIEWER = str(uuid.uuid4())
STATES = [{"id": str(uuid.uuid4()), "name": name, "type": kind} for name, kind in (("Backlog", "backlog"), ("Todo", "unstarted"), ("Doing", "started"), ("Done", "completed"))]
CREATE = "mutation($i:IssueCreateInput!){ issueCreate(input:$i){ success issue{ id identifier title } } }"


class Scripted:
    """Stands in for api.linear.app: answers the preflight, creates, finds and deletes."""

    def __init__(self, org="check_onboarding", teams=(("CHE", TEAM),)):
        self.org, self.teams, self.calls, self.issues = org, teams, [], {}

    def __call__(self, payload, headers):
        body = json.loads(payload)
        self.calls.append((body, headers))
        query, variables = body["query"], body["variables"]
        if "organization" in query:
            teams = [{"id": uid, "key": key, "name": "Check team"} for key, uid in self.teams]
            return 200, {"data": {"organization": {"name": self.org}, "teams": {"nodes": teams}, "viewer": {"id": VIEWER, "name": "Viewer Person"}}}
        if "defaultIssueState" in query:
            return 200, {"data": {"team": {"id": variables["id"], "defaultIssueState": {"id": STATES[0]["id"]}, "states": {"nodes": STATES}}}}
        if "issueDelete" in query:
            self.issues.pop(variables["id"])
            return 200, {"data": {"issueDelete": {"success": True}}}
        if "issues(filter" in query:
            prefix = variables["f"]["title"].get("startsWith") or variables["f"]["title"].get("eq")
            return 200, {"data": {"issues": {"nodes": [{"id": uid} for uid, title in self.issues.items() if title.startswith(prefix)]}}}
        if "issueCreate" in query:
            uid = str(uuid.uuid4())
            self.issues[uid] = variables["i"]["title"].strip()
            return 200, {"data": {"issueCreate": {"success": True, "issue": {"id": uid, "identifier": f"CHE-{len(self.issues) + 8}", "title": self.issues[uid]}}}}
        return 200, {"data": None, "errors": [{"message": f"Entity not found: Issue {TEAM}", "extensions": {"code": "INPUT_ERROR"}}]}

    def mutations(self):
        return [body["query"] for body, _ in self.calls if body["query"].startswith("mutation")]


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "env"
    path.write_text(f"# scratch\nexport LINEAR_SCRATCH_API_KEY='{KEY}'\n")
    return path


def verified(send=None):
    live = w.Live(KEY, "abcd1234", send or Scripted())
    ctx, _ = live.preflight()
    return live, ctx


def test_fill_substitutes_whole_and_inline_placeholders():
    ctx = {"run": "ab12", "n": 7, "team_id": TEAM}
    assert w.fill({"i": {"teamId": "$team_id", "title": "PROBE-$run a &%$ b", "n": "$n", "list": ["$n"]}}, ctx) == {"i": {"teamId": TEAM, "title": "PROBE-ab12 a &%$ b", "n": 7, "list": [7]}}
    with pytest.raises(KeyError):
        w.fill("$missing", ctx)


def test_capture_follows_paths_and_numbers_get_a_successor():
    ctx = {}
    w.capture(ctx, {"issueCreate": {"issue": {"id": "x", "number": 9}}}, {"issue1": "issueCreate.issue.id", "n": "issueCreate.issue.number", "gone": "issueCreate.comment.id"})
    assert ctx == {"issue1": "x", "n": 9, "n_next": 10}


def test_run_case_skips_steps_whose_placeholder_was_never_captured():
    class Echo:
        def post(self, query, variables):
            return 200, {"data": {"issueCreate": None}}

    case = {"name": "c", "steps": [{"query": "{ viewer{id} }", "capture": {"issue1": "issueCreate.issue.id"}}, {"query": "{ viewer{id} }", "vars": {"id": "$issue1"}}]}
    assert w.run_case(Echo(), case, {})[1] == {"skipped": "no $issue1"}


def test_reduce_keeps_probe_literals_and_classes_tenant_values():
    created = "2026-12-02T10:00:00.000Z"
    ctx = w.context({"id": TEAM, "key": "CHE", "name": "Check team"}, STATES, STATES[0]["id"], {"id": VIEWER, "name": "Viewer Person"}, "ab12cd34") | {
        "issue1": "i-1",
        "issue1_n": 9,
        "issue1_n_next": 10,
    }
    issue = {
        "id": "i-1",
        "number": 10,
        "title": "PROBE-ab12cd34 Grüße",
        "description": None,
        "url": f"https://linear.app/check/issue/CHE-10/probe-ab12cd34-grue#comment-{uuid.uuid4().hex[:8]}",
        "createdAt": created,
        "updatedAt": created,
        "team": {"id": TEAM},
        "state": {"id": STATES[2]["id"], "type": "started"},
        "creator": {"id": str(uuid.uuid4())},
        "identifier": "CHE-10",
        "lastSyncId": 123.5,
    }
    assert w.reduce(issue, ctx) == {
        "createdAt": "datetime",
        "creator": {"id": "uuid"},
        "description": "null",
        "id": "$issue1",
        "identifier": "str",
        "lastSyncId": "float",
        "number": "$issue1_n_next",
        "state": {"id": "$state_started", "type": "started"},
        "team": {"id": "$team_id"},
        "title": "PROBE-$run Grüße",
        "updatedAt": "=createdAt",
        "url": "url:probe-$run-grue#comment",
    }


def test_reduce_reply_records_every_error_in_order():
    ctx = {"issue1": TEAM, "zero": w.ZERO}
    body = {
        "data": None,
        "errors": [
            {"message": f"Issue {TEAM} missing", "path": ["a"], "extensions": {"code": "INPUT_ERROR", "type": "invalid input", "userPresentableMessage": f"No {w.ZERO}", "meta": {}}},
            {"message": f"other {uuid.uuid4()}", "extensions": {}},
        ],
    }
    assert w.reduce_reply(200, body, ctx) == {
        "http": 200,
        "data": "null",
        "errors": [
            {
                "message": "Issue $issue1 missing",
                "path": ["a"],
                "ext_keys": ["code", "meta", "type", "userPresentableMessage"],
                "code": "INPUT_ERROR",
                "type": "invalid input",
                "userPresentableMessage": "No $zero",
            },
            {"message": "other uuid", "path": None, "ext_keys": []},
        ],
    }


def test_compare_classifies_differences():
    live = {"http": 200, "data": {"issueCreate": {"issue": {"title": "PROBE-$run x", "description": "null", "state": {"id": "$state_default"}}}}}
    fake = {"http": 200, "data": {"issueCreate": {"issue": {"title": "  PROBE-$run x", "description": "", "state": {"id": "uuid"}}}}}
    assert sorted(kind for kind, _ in w.compare_step(live, fake)) == ["VALUE", "VALUE", "VALUE"]
    assert w.compare_step({"http": 200, "data": {"issue": {"startedAt": "datetime"}}}, {"http": 404, "data": "null", "errors": [{"message": "Unsupported"}]})[0][0] == "GAP"
    errors = {"http": 200, "data": "null", "errors": [{"message": "a", "path": ["x"], "ext_keys": ["code"], "code": "INPUT_ERROR"}]}
    assert [kind for kind, _ in w.compare_step(errors, {**errors, "errors": [{**errors["errors"][0], "message": "b"}]})] == ["MESSAGE"]
    assert [kind for kind, _ in w.compare_step(errors, {"http": 200, "data": {"x": None}})] == ["ENVELOPE", "SHAPE"]


def test_report_accepts_value_paths_without_accepting_the_whole_class(capsys):
    accepted = {"classes": {}, "cases": {}, "patterns": {"VALUE": {"*.createdAt": "live timestamps differ from the frozen fake clock"}}}
    rows = [{"name": "timestamp", "found": [("VALUE", 'step 1: $.issue.createdAt: live="datetime" fake="$issue1_u"')]}]
    assert not w.report(rows, accepted)
    assert "1 cases, 0 same, 1 accepted, 0 unexpected" in capsys.readouterr().out
    rows[0]["found"] = [("VALUE", 'step 1: $.issue.title: live="a" fake="b"')]
    assert w.report(rows, accepted)
    assert "1 unexpected" in capsys.readouterr().out


def test_fake_compared_with_its_own_recording_has_no_differences(tmp_path, capsys):
    cases = json.loads(w.CASES.read_text())
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps({"cases": w.against_fake(cases)}))
    with pytest.raises(SystemExit) as done:
        w.main(["--compare", str(path)])
    assert done.value.code == 0
    assert f"{len(cases)} cases, {len(cases)} same, 0 accepted, 0 unexpected" in capsys.readouterr().out
    recorded = json.loads(path.read_text())
    recorded["cases"][0]["steps"][0]["data"]["issueCreate"]["issue"]["title"] = "PROBE-$run trimmed"
    path.write_text(json.dumps(recorded))
    with pytest.raises(SystemExit) as done:
        w.main(["--compare", str(path)])
    assert done.value.code == 1
    assert "== VALUE" in capsys.readouterr().out


def test_corpus_covers_the_requested_facts():
    names = {case["name"] for case in json.loads(w.CASES.read_text())}
    for name in ("create/trim", "create/sequence", "update/same-state", "update/each-state-type", "comment/reply-to-reply", "multi/valid-then-invalid", "create/accent"):
        assert name in names


def test_read_key_reads_only_the_named_line(tmp_path, env):
    assert w.read_key(env) == KEY
    other = tmp_path / "other"
    other.write_text("LINEAR_API_KEY=nope\n")
    with pytest.raises(SystemExit) as failed:
        w.read_key(other)
    assert "nope" not in str(failed.value)


@pytest.mark.parametrize(
    "transport",
    [Scripted(org="someone_else"), Scripted(teams=(("CHE", TEAM), ("OPS", str(uuid.uuid4())))), Scripted(teams=(("ENG", TEAM),))],
    ids=["wrong-org", "two-teams", "wrong-key"],
)
def test_record_aborts_before_any_write_outside_the_scratch_workspace(tmp_path, env, transport):
    with pytest.raises(w.Unsafe):
        w.record(tmp_path / "fixture.json", env, json.loads(w.CASES.read_text()), transport)
    assert transport.mutations() == [] and not (tmp_path / "fixture.json").exists()


def test_mutation_before_preflight_is_refused():
    transport = Scripted()
    with pytest.raises(w.Unsafe):
        w.Live(KEY, "abcd1234", transport).post(CREATE, {"i": {"teamId": TEAM, "title": "PROBE-abcd1234 x"}})
    assert transport.calls == []


OTHER = str(uuid.uuid4())
REFUSED = {
    "not-allowlisted": ("mutation($id:String!){ issueArchive(id:$id){ success } }", {"id": OTHER}),
    "allowlisted-plus-other": ('mutation($i:IssueCreateInput!){ issueCreate(input:$i){ issue{id} } teamDelete(id:"x"){ success } }', {"i": {"teamId": TEAM, "title": "PROBE-abcd1234 x"}}),
    "other-team": (CREATE, {"i": {"teamId": OTHER, "title": "PROBE-abcd1234 x"}}),
    "no-prefix": (CREATE, {"i": {"teamId": TEAM, "title": "Real work"}}),
    "other-run-prefix": (CREATE, {"i": {"teamId": TEAM, "title": "PROBE-ffff0000 x"}}),
    "existing-parent": (CREATE, {"i": {"teamId": TEAM, "title": "PROBE-abcd1234 x", "parentId": "CHE-1"}}),
    "foreign-state": (CREATE, {"i": {"teamId": TEAM, "title": "PROBE-abcd1234 x", "stateId": OTHER}}),
    "extra-input": (CREATE, {"i": {"teamId": TEAM, "title": "PROBE-abcd1234 x", "assigneeId": VIEWER}}),
    "no-issue-id": ("mutation($i:IssueCreateInput!){ issueCreate(input:$i){ success } }", {"i": {"teamId": TEAM, "title": "PROBE-abcd1234 x"}}),
    "inline-other-team": (f'mutation{{ issueCreate(input:{{teamId:"{OTHER}",title:"PROBE-abcd1234 x"}}){{ issue{{id}} }} }}', {}),
    "update-existing": ("mutation($id:String!){ issueUpdate(id:$id,input:{stateId:null}){ success } }", {"id": "CHE-1"}),
    "update-other-field": ('mutation($id:String!){ issueUpdate(id:$id,input:{title:"x"}){ success } }', {"id": w.ZERO}),
    "comment-existing": ('mutation{ commentCreate(input:{issueId:"CHE-3",body:"hi"}){ success } }', {}),
    "comment-foreign-parent": ("mutation($c:CommentCreateInput!){ commentCreate(input:$c){ success } }", {"c": {"issueId": w.ZERO, "body": "hi", "parentId": OTHER}}),
    "delete-outside-cleanup": ("mutation($id:String!){ issueDelete(id:$id){ success } }", {"id": w.ZERO}),
    "subscription": ("subscription { issues { id } }", {}),
    "fragment-root": ('mutation { ...F } fragment F on Mutation { issueDelete(id:"x"){ success } }', {}),
    "unparseable": ("mutation { issueDelete(id:", {}),
}


@pytest.mark.parametrize("name", REFUSED)
def test_guard_refuses_unsafe_documents_without_sending(name):
    transport = Scripted()
    live, _ = verified(transport)
    sent = len(transport.calls)
    with pytest.raises(GraphQLSyntaxError if name == "unparseable" else w.Unsafe):
        live.post(*REFUSED[name])
    assert len(transport.calls) == sent


def test_guard_allows_this_runs_issues_and_zero_uuids_only():
    transport = Scripted()
    live, ctx = verified(transport)
    created = live.post(CREATE, {"i": {"teamId": TEAM, "title": "  PROBE-abcd1234 parent  "}})[1]["data"]["issueCreate"]["issue"]
    live.post(CREATE, {"i": {"teamId": TEAM, "title": "PROBE-abcd1234 child", "parentId": created["identifier"], "stateId": ctx["state_started"]}})
    live.post(CREATE, {"i": {"teamId": w.ZERO, "title": "   "}})
    live.post("mutation($id:String!,$s:String){ issueUpdate(id:$id,input:{stateId:$s}){ success } }", {"id": created["id"], "s": "00000000-0000-0000-0000-000000000000"})
    live.post("mutation($c:CommentCreateInput!){ commentCreate(input:$c){ success } }", {"c": {"issueId": created["identifier"], "body": "  hi  ", "parentId": w.ZERO}})
    with pytest.raises(w.Unsafe):
        live.cleaning = True
        live.post(w.DELETE, {"id": str(uuid.uuid4())})


def test_request_cap_keeps_room_for_cleanup(monkeypatch):
    transport = Scripted()
    live, _ = verified(transport)
    for index in range(10):
        live.post(CREATE, {"i": {"teamId": TEAM, "title": f"PROBE-abcd1234 {index}"}})
    live.sent = w.CAP - len(live.created) - 4
    with pytest.raises(w.Unsafe, match="cap"):
        live.post("{ viewer{id} }")
    assert live.cleanup() == {"created": 10, "deleted": 10, "remaining": 0} and live.sent <= w.CAP


def test_record_cleans_up_in_finally_when_the_corpus_aborts(tmp_path, env, capsys):
    transport = Scripted()
    cases = [
        {"name": "ok", "steps": [{"query": CREATE, "vars": {"i": {"teamId": "$team_id", "title": "PROBE-$run one"}}}]},
        {"name": "bad", "steps": [{"query": 'mutation{ teamDelete(id:"x"){ success } }'}]},
    ]
    with pytest.raises(w.Unsafe):
        w.record(tmp_path / "fixture.json", env, cases, transport)
    assert transport.issues == {} and not (tmp_path / "fixture.json").exists()
    assert "created 1, deleted 1, remaining 0" in capsys.readouterr().out


def test_record_deletes_uncaptured_probe_issues_found_by_prefix(tmp_path, env):
    transport = Scripted()
    cases = [{"name": "partial", "steps": [{"query": CREATE, "vars": {"i": {"teamId": "$team_id", "title": "PROBE-$run kept"}}}]}]
    original = transport.__call__

    def lose_the_reply(payload, headers):
        status, body = original(payload, headers)
        return (status, {"data": None, "errors": [{"message": "later root failed"}]}) if "issueCreate" in payload else (status, body)

    w.record(tmp_path / "fixture.json", env, cases, lose_the_reply)
    assert transport.issues == {}


def test_record_sends_the_raw_key_and_keeps_it_and_tenant_values_out_of_the_fixture(tmp_path, env, capsys):
    transport = Scripted()
    cases = [
        {"name": "create", "steps": [{"query": CREATE, "vars": {"i": {"teamId": "$team_id", "title": "PROBE-$run one"}}, "capture": {"issue1": "issueCreate.issue.id"}}]},
        {"name": "read", "steps": [{"query": "query($id:String!){ issue(id:$id){ id } }", "vars": {"id": "$team_id"}}]},
    ]
    w.record(tmp_path / "fixture.json", env, cases, transport)
    assert {headers["Authorization"] for _, headers in transport.calls} == {KEY}
    text = (tmp_path / "fixture.json").read_text()
    for value in (KEY, TEAM, VIEWER, "Viewer Person", "check_onboarding", *(state["id"] for state in STATES)):
        assert value not in text
    assert KEY not in capsys.readouterr().out and KEY not in repr(w.Live(KEY, "x"))
    assert json.loads(text)["cases"][0]["steps"][0]["data"]["issueCreate"]["issue"]["title"] == "PROBE-$run one"


def test_assert_clean_refuses_a_leak():
    with pytest.raises(w.Unsafe):
        w.assert_clean('{"x": "Viewer Person"}', {"Viewer Person"})


def test_plan_sends_nothing(monkeypatch, capsys):
    monkeypatch.setattr(w, "https_post", lambda *args: pytest.fail("plan sent a request"))
    w.main(["--plan"])
    out = capsys.readouterr().out
    assert "comment/reply-to-reply: mutation:issueCreate mutation:commentCreate" in out and "91 cases" in out
