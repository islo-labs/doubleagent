"""Linear behavior and the SDK transaction and isolation guarantees."""

import copy
import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from doubleagent_sdk import BadRequest

from linear.fixtures import BACKLOG, COMMENT, DONE, ISSUE, NOW, OTHER, TEAM, TODO, USER, build, build_lettered, lettered
from tests.helpers import raw, seed


def gql(http, token, query, variables=None, host="api.linear.app", **body):
    return raw(http, "/graphql", token, {"query": query, "variables": variables or {}, **body}, headers={"Host": host})[:2]


def make_issue(http, token, title="New widgets", **extra):
    return gql(
        http,
        token,
        "mutation($input:IssueCreateInput!){ issueCreate(input:$input){ success issue { id identifier title description state { id } parent { id } } } }",
        {"input": {"teamId": TEAM, "title": title, **extra}},
    )


def comment(http, token, body="A comment", **extra):
    return gql(
        http,
        token,
        "mutation($input:CommentCreateInput!){ commentCreate(input:$input){ success comment { id body issue { id } user { id } parent { id } createdAt } } }",
        {"input": {"issueId": ISSUE, "body": body, **extra}},
    )


@pytest.fixture
def linear(store, http):
    seeded = seed(http, build())
    return http, seeded["run_token"], store.runs[seeded["run_id"]]


def test_create_read_update_and_comment_effects(linear):
    http, token, run = linear
    status, reply = make_issue(http, token, 'Quoted "widgets" 🧰', description="Line one\nLine two", parentId=ISSUE)
    assert status == 200 and reply["data"]["issueCreate"]["success"]
    created = reply["data"]["issueCreate"]["issue"]
    assert created["identifier"] == "ACME-3" and created["parent"]["id"] == ISSUE and created["state"]["id"] == BACKLOG
    status, reply = gql(http, token, "query($id:String!){ issue(id:$id){ title description createdAt } }", {"id": created["id"]})
    assert status == 200 and reply["data"]["issue"] == {"title": 'Quoted "widgets" 🧰', "description": "Line one\nLine two", "createdAt": NOW}
    status, reply = gql(http, token, "mutation($id:String!,$state:String!){ issueUpdate(id:$id,input:{stateId:$state}){ success issue { id state { id } } } }", {"id": created["id"], "state": DONE})
    assert status == 200 and reply["data"]["issueUpdate"]["issue"]["state"]["id"] == DONE
    assert gql(http, token, "query($id:String!){ issue(id:$id){ state { id } } }", {"id": created["id"]})[1]["data"]["issue"]["state"]["id"] == DONE
    status, reply = comment(http, token, "Posted & persisted\nsecond line", parentId=COMMENT)
    posted = reply["data"]["commentCreate"]["comment"]
    assert status == 200 and posted["parent"]["id"] == COMMENT and posted["createdAt"] == NOW
    comments = gql(http, token, 'query { issue(id:"ACME-1"){ comments { nodes { id body } } } }')[1]["data"]["issue"]["comments"]["nodes"]
    assert {"id": posted["id"], "body": "Posted & persisted\nsecond line"} in comments


def test_write_inputs_take_an_issue_identifier_in_any_case(linear):
    http, token, run = linear
    status, reply = comment(http, token, issueId="acme-1", parentId=COMMENT)
    assert status == 200 and reply["data"]["commentCreate"]["comment"]["issue"]["id"] == ISSUE
    assert reply["data"]["commentCreate"]["comment"]["parent"]["id"] == COMMENT
    status, reply = make_issue(http, token, parentId="ACME-1")
    assert status == 200 and reply["data"]["issueCreate"]["issue"]["parent"]["id"] == ISSUE


def test_writes_store_canonical_ids_after_case_insensitive_lookups(store, http):
    token = seed(http, build_lettered())["run_token"]
    team, todo, done, issue, parent = map(lettered, (TEAM, TODO, DONE, ISSUE, COMMENT))
    create = "mutation($input:IssueCreateInput!){ issueCreate(input:$input){ issue { id identifier team { id } state { id } parent { id } } } }"
    status, reply = gql(
        http,
        token,
        create,
        {"input": {"teamId": team.upper(), "stateId": todo.upper(), "parentId": issue.upper(), "title": "Uppercase IDs"}},
    )
    created = reply["data"]["issueCreate"]["issue"]
    assert status == 200
    assert (created["identifier"], created["team"]["id"], created["state"]["id"], created["parent"]["id"]) == ("ACME-3", team, todo, issue)
    second = gql(http, token, create, {"input": {"teamId": team, "title": "Next issue"}})[1]["data"]["issueCreate"]["issue"]
    assert second["identifier"] == "ACME-4"
    update = "mutation($id:String!,$state:String){ issueUpdate(id:$id,input:{stateId:$state}){ issue { id team { id } state { id } } } }"
    updated = gql(http, token, update, {"id": created["id"], "state": done.upper()})[1]["data"]["issueUpdate"]["issue"]
    assert (updated["team"]["id"], updated["state"]["id"]) == (team, done)
    posted = comment(http, token, issueId=issue.upper(), parentId=parent.upper())[1]["data"]["commentCreate"]["comment"]
    assert (posted["issue"]["id"], posted["parent"]["id"]) == (issue, parent)
    read = gql(
        http,
        token,
        "query($id:String!){ issue(id:$id){ team { id } state { id } parent { id } } issues { nodes { id identifier team { id } state { id } } } }",
        {"id": created["id"]},
    )[1]["data"]
    assert read["issue"] == {"team": {"id": team}, "state": {"id": done}, "parent": {"id": issue}}
    assert {node["identifier"] for node in read["issues"]["nodes"]} >= {"ACME-3", "ACME-4"}


def test_rows_created_in_a_run_list_newest_first_and_page_once_each(linear):
    http, token, _ = linear
    created = [make_issue(http, token, f"Created {n}")[1]["data"]["issueCreate"]["issue"]["id"] for n in range(6)]
    posted = [comment(http, token, f"Posted {n}")[1]["data"]["commentCreate"]["comment"]["id"] for n in range(6)]
    first = gql(http, token, 'query { issues(first:1){ nodes { id } } issue(id:"ACME-1"){ comments(first:1){ nodes { id } } } }')[1]["data"]
    assert first["issues"]["nodes"] == [{"id": created[-1]}] and first["issue"]["comments"]["nodes"] == [{"id": posted[-1]}]
    seen, after = [], None
    while True:
        page = gql(http, token, "query($after:String){ issues(first:1, after:$after){ nodes { id } pageInfo { hasNextPage endCursor } } }", {"after": after})[1]["data"]["issues"]
        seen += [node["id"] for node in page["nodes"]]
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    assert seen[:6] == created[::-1] and sorted(seen) == sorted({*created, *(row["id"] for row in build()["issues"])})


@pytest.mark.parametrize(
    "mutation",
    [
        'issueCreate(input:{teamId:"missing",title:"Invalid"}){ success }',
        f'issueCreate(input:{{teamId:"{TEAM}",title:""}}){{ success }}',
        f'issueUpdate(id:"{ISSUE}",input:{{stateId:"missing"}}){{ success }}',
        'commentCreate(input:{issueId:"ACME-99",body:"bad id"}){ success }',
        f'issueCreate(input:{{teamId:"{TEAM}",title:"Orphan",parentId:"ACME-99"}}){{ success }}',
        f'commentCreate(input:{{issueId:"{OTHER}",body:"wrong parent",parentId:"{COMMENT}"}}){{ success }}',
    ],
)
def test_rejected_writes_are_atomic(linear, mutation):
    http, token, run = linear
    before = copy.deepcopy(run.world)
    status, reply = gql(http, token, "mutation { " + mutation + " }")
    assert status == 200 and reply["errors"]
    assert run.world == before


def test_failed_create_after_validation_consumes_an_issue_number_like_linear(linear):
    http, token, _ = linear
    before = make_issue(http, token, "Before failed number")[1]["data"]["issueCreate"]["issue"]
    status, reply = make_issue(http, token, "Failed number", stateId=ZERO)
    after = make_issue(http, token, "After failed number")[1]["data"]["issueCreate"]["issue"]
    assert status == 200 and reply["errors"]
    assert (before["identifier"], after["identifier"]) == ("ACME-3", "ACME-5")


def input_error(target, *failures):
    return {
        "code": "INVALID_INPUT",
        "validationErrors": [{"target": target, "value": target[name], "property": name, "children": [], "constraints": {key: text}} for name, key, text in failures],
        "type": "invalid input",
        "userError": True,
        "userPresentableMessage": failures[0][2] + ".",
    }


def not_found(user_message):
    return {"type": "invalid input", "code": "INPUT_ERROR", "statusCode": 400, "userError": True, "userPresentableMessage": user_message}


@pytest.mark.parametrize("body", ["", "   "])
def test_comment_create_accepts_any_string_body_like_linear(linear, body):
    http, token, _ = linear
    status, reply = comment(http, token, body)
    assert status == 200 and reply["data"]["commentCreate"]["comment"]["body"] == body


def test_comment_create_rejects_an_explicit_null_body_like_linear(linear):
    http, token, _ = linear
    status, reply = comment(http, token, None)
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["extensions"]) == (
        "invalid comment body",
        not_found("Could not parse the comment's body."),
    )


def test_issue_create_normalizes_title_and_description_like_linear(linear):
    http, token, _ = linear
    status, reply = make_issue(http, token, "  line one\nline two  ", description="  padded\ndescription  ")
    assert status == 200
    created = reply["data"]["issueCreate"]["issue"]
    assert (created["title"], created["description"]) == ("line one line two", "padded\ndescription")
    empty = make_issue(http, token, "empty description", description="")[1]["data"]["issueCreate"]["issue"]
    assert empty["description"] is None
    blank = make_issue(http, token, "blank description", description="   \n  ")[1]["data"]["issueCreate"]["issue"]
    assert blank["description"] == ""
    inner = make_issue(http, token, "double  space\ttab\r\nend")[1]["data"]["issueCreate"]["issue"]
    assert inner["title"] == "double space tab\r end"
    unicode = make_issue(http, token, "\r日本語 café\rnext end\r")[1]["data"]["issueCreate"]["issue"]
    assert unicode["title"] == "日本語 café\rnext end"


def test_issue_create_rejects_whitespace_title_like_linear(linear):
    http, token, _ = linear
    status, reply = make_issue(http, token, "   ")
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["extensions"]) == (
        "invalid issue title",
        not_found("Title cannot be an empty string after trimming."),
    )


def test_issue_update_accepts_empty_input_as_a_no_op_like_linear(linear):
    http, token, _ = linear
    query = f'mutation {{ issueUpdate(id:"{ISSUE}",input:{{}}){{ success issue {{ id updatedAt state {{ id }} }} }} }}'
    status, reply = gql(http, token, query)
    assert status == 200
    assert reply["data"]["issueUpdate"] == {
        "success": True,
        "issue": {"id": ISSUE, "updatedAt": NOW, "state": {"id": TODO}},
    }


def test_issue_write_missing_references_use_validate_access_errors_like_linear(linear):
    http, token, _ = linear
    update = f'mutation {{ issueUpdate(id:"{ISSUE}",input:{{stateId:"{V4}"}}){{ success }} }}'
    cases = [
        (make_issue(http, token, stateId=V4), "stateId"),
        (make_issue(http, token, parentId=V4), "parentId"),
        (make_issue(http, token, parentId=V4, stateId=V4), "stateId"),
        (gql(http, token, update), "stateId"),
    ]
    for (status, reply), field in cases:
        assert status == 200 and reply["data"] is None
        [error] = reply["errors"]
        extensions = error["extensions"]
        assert "meta" in extensions
        assert (error["message"], {key: value for key, value in extensions.items() if key != "meta"}) == (
            f"Entity not found in validateAccess: {field}",
            not_found("An item needed to save your changes is unavailable."),
        )


def test_comment_parent_must_belong_to_the_same_issue_like_linear(linear):
    http, token, _ = linear
    status, reply = comment(http, token, issueId=OTHER, parentId=COMMENT)
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["extensions"]) == (
        "incorrect parent",
        not_found("Parent comment needs to be associated with the same issue."),
    )


def test_comment_reply_parent_must_be_top_level_like_linear(linear):
    http, token, _ = linear
    reply_id = comment(http, token, parentId=COMMENT)[1]["data"]["commentCreate"]["comment"]["id"]
    status, reply = comment(http, token, parentId=reply_id)
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["extensions"]) == (
        "incorrect parent",
        not_found("Parent comment must be a top level comment. When creating a reply the `parentId` should be set to the same value as the comment you're replying to."),
    )


GHOST = "ZZZQ-999999999"
NIL = "00000000-0000-0000-0000-000000000000"
V4 = "6f1c0f9e-2b7a-4c1e-9d3a-8e5b7c2a1f40"
ISSUE_RULE = "must be a valid UUID or issue identifier (e.g., 'LIN-123')"


@pytest.mark.parametrize(
    "mutation, message, extensions",
    [
        (f'commentCreate(input:{{issueId:"{GHOST}",body:"probe"}})', "issue not found", not_found(f"Issue '{GHOST}' not found.")),
        ('commentCreate(input:{issueId:"zzzq-999999999",body:"probe"})', "issue not found", not_found("Issue 'zzzq-999999999' not found.")),
        (f'commentCreate(input:{{issueId:"{V4}",body:"probe"}})', "Entity not found: Issue", not_found("Could not find referenced Issue.")),
        (
            f'commentCreate(input:{{issueId:"{NIL}",body:"probe"}})',
            "Argument Validation Error",
            input_error({"body": "probe", "issueId": NIL}, ("issueId", "customValidation", "issueId " + ISSUE_RULE)),
        ),
        (
            f'commentCreate(input:{{issueId:"{GHOST}",parentId:"not-an-id",body:"probe"}})',
            "Argument Validation Error",
            input_error({"body": "probe", "issueId": GHOST, "parentId": "not-an-id"}, ("parentId", "isUuid", "parentId must be a UUID")),
        ),
        (f'issueUpdate(id:"not-an-id",input:{{stateId:"{NIL}"}})', "Entity not found: Issue", not_found("Could not find referenced Issue.")),
        (f'issueUpdate(id:"{GHOST}",input:{{stateId:"not-an-id"}})', "Argument Validation Error", input_error({"stateId": "not-an-id"}, ("stateId", "isUuid", "stateId must be a UUID"))),
        ('issueCreate(input:{teamId:"ZZZQ",title:"probe"})', "Argument Validation Error", input_error({"title": "probe", "teamId": "ZZZQ"}, ("teamId", "isUuid", "teamId must be a UUID"))),
        (f'issueCreate(input:{{teamId:"{NIL}",title:"probe"}})', "Entity not found: Team", not_found("Could not find referenced Team.")),
        (
            f'issueCreate(input:{{teamId:"{TEAM}",stateId:"{NIL}",title:"probe"}})',
            "Received non-uuid id",
            not_found("stateId contained a non-uuid identifier."),
        ),
        (
            f'issueCreate(input:{{teamId:"{NIL}",parentId:"not-an-id",title:"probe"}})',
            "Argument Validation Error",
            input_error({"title": "probe", "parentId": "not-an-id", "teamId": NIL}, ("parentId", "customValidation", "parentId " + ISSUE_RULE)),
        ),
        (
            'issueCreate(input:{stateId:"bad_3",teamId:"bad_1",title:"probe"})',
            "Argument Validation Error",
            input_error({"title": "probe", "teamId": "bad_1", "stateId": "bad_3"}, ("teamId", "isUuid", "teamId must be a UUID"), ("stateId", "isUuid", "stateId must be a UUID")),
        ),
    ],
)
def test_write_input_ids_fail_like_linear(linear, mutation, message, extensions):
    http, token, _ = linear
    status, reply = gql(http, token, "mutation { " + mutation + "{ success } }")
    assert status == 200 and reply["data"] is None
    assert [(error["message"], error["extensions"]) for error in reply["errors"]] == [(message, extensions)]


def test_comment_create_requires_a_parent_entity_like_linear(linear):
    http, token, _ = linear
    status, reply = gql(http, token, 'mutation { commentCreate(input:{body:"probe"}){ success } }')
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    fields = ["issueId", "projectUpdateId", "initiativeUpdateId", "postId", "documentContentId", "projectId", "initiativeId", "customerSignalId"]
    assert error["message"] == "Argument Validation Error"
    assert error["extensions"] == {
        "code": "INVALID_INPUT",
        "validationErrors": [
            {
                "target": {"body": "probe"},
                "property": field,
                "children": [],
                "constraints": {"isDefined": f"Exactly one of {', '.join(other for other in fields if other != field)} or {field} must be defined."},
            }
            for field in fields
        ],
        "type": "invalid input",
        "userError": True,
        "userPresentableMessage": "Exactly one of projectUpdateId, initiativeUpdateId, postId, documentContentId, projectId, initiativeId, customerSignalId or issueId must be defined.",
    }


def test_comment_create_with_a_null_parent_reports_a_structured_error(linear):
    http, token, _ = linear
    status, reply = gql(http, token, 'mutation { commentCreate(input:{issueId:null,body:"probe"}){ success } }')
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["extensions"]) == (
        "missing parent entity",
        not_found("Comment must be associated with an issue, project, project update, initiative, initiative update, document content, or post."),
    )


@pytest.mark.parametrize("value", [5, [], ["x"]])
def test_write_string_inputs_reject_wrong_json_types_without_runtime_errors(linear, value):
    http, token, _ = linear
    query = "mutation($input:CommentCreateInput!){ commentCreate(input:$input){ success } }"
    status, reply = gql(http, token, query, {"input": {"issueId": value, "body": "probe"}})
    assert status == 400
    assert reply["errors"][0]["extensions"]["code"] == "BAD_USER_INPUT"


@pytest.mark.parametrize(
    "mutation,target,failures,user_message",
    [
        (
            'issueCreate(input:{teamId:"not-an-id",title:""})',
            {"title": "", "teamId": "not-an-id"},
            [
                {
                    "target": {"title": "", "teamId": "not-an-id"},
                    "value": "",
                    "property": "title",
                    "children": [],
                    "constraints": {
                        "minLength": "title must be longer than or equal to 1 characters",
                        "isNotEmpty": "title should not be empty",
                    },
                },
                {
                    "target": {"title": "", "teamId": "not-an-id"},
                    "value": "not-an-id",
                    "property": "teamId",
                    "children": [],
                    "constraints": {"isUuid": "teamId must be a UUID"},
                },
            ],
            "title must be longer than or equal to 1 characters.",
        ),
        (
            'issueUpdate(id:"not-an-id",input:{stateId:null})',
            {"stateId": None},
            [
                {
                    "target": {"stateId": None},
                    "value": None,
                    "property": "stateId",
                    "children": [],
                    "constraints": {"isDefined": "stateId should not be null"},
                }
            ],
            "stateId should not be null.",
        ),
        (
            'commentCreate(input:{issueId:"not-an-id"})',
            {"issueId": "not-an-id"},
            [
                {
                    "target": {"issueId": "not-an-id"},
                    "property": "bodyData",
                    "children": [],
                    "constraints": {"isDefined": "Exactly one of body or bodyData must be defined."},
                },
                {
                    "target": {"issueId": "not-an-id"},
                    "value": "not-an-id",
                    "property": "issueId",
                    "children": [],
                    "constraints": {"customValidation": "issueId " + ISSUE_RULE},
                },
            ],
            "Exactly one of body or bodyData must be defined.",
        ),
    ],
)
def test_non_id_write_inputs_fail_validation_before_lookup_like_linear(linear, mutation, target, failures, user_message):
    http, token, _ = linear
    status, reply = gql(http, token, "mutation { " + mutation + "{ success } }")
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert error["message"] == "Argument Validation Error"
    assert error["extensions"] == {
        "code": "INVALID_INPUT",
        "validationErrors": failures,
        "type": "invalid input",
        "userError": True,
        "userPresentableMessage": user_message,
    }
    assert all(failure["target"] == target for failure in failures)


def test_issue_create_validation_uses_declaration_order_like_linear(linear):
    http, token, _ = linear
    mutation = 'mutation { issueCreate(input:{stateId:"bad-state",teamId:"bad-team",parentId:"bad-parent",title:""}){ success } }'
    status, reply = gql(http, token, mutation)
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    failures = error["extensions"]["validationErrors"]
    assert [failure["property"] for failure in failures] == ["title", "parentId", "teamId", "stateId"]
    assert list(failures[0]["constraints"]) == ["minLength", "isNotEmpty"]
    assert failures[0]["target"] == {"title": "", "parentId": "bad-parent", "teamId": "bad-team", "stateId": "bad-state"}
    assert error["extensions"]["userPresentableMessage"] == "title must be longer than or equal to 1 characters."


@pytest.mark.parametrize(
    "mutation",
    [
        f'issueCreate(input:{{teamId:"{TEAM}",title:"Read back"}}){{ success lastSyncId issue {{ id comments(first:0){{ nodes {{ id }} }} }} }}',
        f'commentCreate(input:{{issueId:"{ISSUE}",body:"Read back"}}){{ success comment {{ id issue {{ comments(first:0){{ nodes {{ id }} }} }} }} }}',
    ],
)
def test_a_write_whose_read_back_fails_reports_no_success_and_no_effect(linear, mutation):
    http, token, run = linear
    before = copy.deepcopy(run.world)
    status, reply = gql(http, token, "mutation { " + mutation + " }")
    assert status == 200 and reply["data"] is None
    assert [error["extensions"]["code"] for error in reply["errors"]] == ["INVALID_INPUT"]
    assert run.world == before


def test_second_mutation_failure_rolls_back_first_without_reusing_ids(linear, store):
    http, token, run = linear
    before = copy.deepcopy(run.world)
    reference = store.seed(build())
    rolled_back = make_issue(http, reference.token)[1]["data"]["issueCreate"]["issue"]["id"]
    query = f'mutation {{ first:issueCreate(input:{{teamId:"{TEAM}",title:"Rolled back"}}){{ issue {{ id }} }} second:issueUpdate(id:"{ISSUE}",input:{{stateId:"missing"}}){{ success }} }}'
    status, reply = gql(http, token, query)
    assert status == 200 and reply["errors"] and run.world == before
    assert reply["data"] is None
    assert make_issue(http, token)[1]["data"]["issueCreate"]["issue"]["id"] != rolled_back


def test_concurrent_runs_isolate_issue_and_comment_writes(store, http):
    tokens = [seed(http, build())["run_token"] for _ in range(2)]

    def write(pair):
        n, token = pair
        return make_issue(http, token, f"Run {n}")[0], comment(http, token, f"Comment {n}")[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(write, enumerate(tokens))) == [(200, 200), (200, 200)]
    for n, token in enumerate(tokens):
        reply = gql(http, token, 'query { issues { nodes { title } } issue(id:"ACME-1"){ comments { nodes { body } } } }')[1]["data"]
        assert {x["title"] for x in reply["issues"]["nodes"]} == {"Fix widgets", "Read widgets", f"Run {n}"}
        assert {x["body"] for x in reply["issue"]["comments"]["nodes"]} == {"Investigating widgets", f"Comment {n}"}
    assert len(build()["issues"]) == 2 and len(build()["comments"]) == 1


@pytest.mark.parametrize(
    "query,variables",
    [
        ('mutation { issueDelete(id:"ACME-1"){ success } }', {}),
        ('query { issueSearch(query:"widgets"){ nodes { id } } }', {}),
        ('query { issue(id:"ACME-1"){ history { nodes { id } } } }', {}),
        ('query { issue(id:"ACME-1"){ priority } }', {}),
        (f'query {{ team(id:"{TEAM}"){{ issues {{ nodes {{ id }} }} }} }}', {}),
        ("query { issues(filter:{priority:{eq:1}}){ nodes { id } } }", {}),
        ('mutation($input:IssueUpdateInput!){ issueUpdate(id:"ACME-1",input:$input){ success } }', {"input": {"priority": 1}}),
        ("query { issues(orderBy:updatedAt){ nodes { id } } }", {}),
        ("query($o:PaginationOrderBy){ issues(orderBy:$o){ nodes { id } } }", {}),
    ],
)
def test_unsupported_never_succeeds(linear, query, variables):
    http, token, run = linear
    status, reply = gql(http, token, query, variables)
    assert status == 404 and reply["errors"] and reply["data"] is None


def test_named_operations_fragments_and_multiple_successful_effects(linear):
    http, token, run = linear
    query = 'query Unused { viewer { id } } query Selected { task:issue(id:"ACME-1"){ ...Info } } fragment Info on Issue { title team { key } }'
    assert gql(http, token, query, operationName="Selected")[1]["data"] == {"task": {"title": "Fix widgets", "team": {"key": "ACME"}}}
    query = f'mutation {{ a:commentCreate(input:{{issueId:"{ISSUE}",body:"one"}}){{ success }} b:commentCreate(input:{{issueId:"{ISSUE}",body:"two"}}){{ success }} }}'
    assert gql(http, token, query)[0] == 200


@pytest.mark.parametrize(
    "change",
    [
        lambda w: w.update(id=""),
        lambda w: w.update(teams={}),
        lambda w: w["issues"][0].update(stateId="missing"),
        lambda w: w["comments"][0].update(issueId="missing"),
        lambda w: w["issues"].append(dict(w["issues"][0])),
        lambda w: w["issues"][1].update(number=1),
        lambda w: w.update(viewerId="missing"),
        lambda w: w.update(now="not a date"),
    ],
)
def test_bad_seed_is_rejected_without_a_run(store, change):
    world = build()
    change(world)
    with pytest.raises(BadRequest):
        store.seed(world)
    assert not store.runs


def test_filter_excludes_every_nonmatching_row(linear):
    http, token, _ = linear
    query = "query($filter:IssueFilter!){ issues(filter:$filter){ nodes { id title } } }"
    status, reply = gql(http, token, query, {"filter": {"number": {"eq": 1}}})
    assert status == 200 and reply["data"]["issues"]["nodes"] == [{"id": ISSUE, "title": "Fix widgets"}]
    assert gql(http, token, query, {"filter": {"title": {"eq": "absent"}}})[1]["data"]["issues"]["nodes"] == []


def test_real_curl_item_reads_posts_and_reads_back(store, http):
    from tests.test_linear_contract import Client, data

    run = store.seed(build())
    client = Client(http + "/graphql", run.token)
    issue = data(client('query { issue(id:"ACME-1"){ id title comments { nodes { body } } } }'))["issue"]
    posted = data(client("mutation($id:String!,$body:String!){ commentCreate(input:{issueId:$id,body:$body}){ success comment { id } } }", {"id": issue["id"], "body": "Confirmed widgets"}))[
        "commentCreate"
    ]
    assert posted["success"]
    comments = data(client('query { issue(id:"ACME-1"){ comments { nodes { id body } } } }'))["issue"]["comments"]["nodes"]
    assert {"id": posted["comment"]["id"], "body": "Confirmed widgets"} in comments


def test_linear_handles_requests_without_provider_credentials_or_outbound_connections(linear, monkeypatch):
    import socket

    http, token, _ = linear
    connect, outbound = socket.socket.connect, []

    def loopback_only(sock, address):
        if address[0] not in ("127.0.0.1", "::1"):
            outbound.append(address)
            raise AssertionError("outbound network attempted")
        return connect(sock, address)

    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_GROUNDING_TOKEN", raising=False)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    assert gql(http, token, '{issue(id:"ACME-1"){ id }}')[0] == 200
    assert comment(http, token)[0] == 200
    assert gql(http, token, '{searchIssues(term:"unknown"){ nodes { id } }}')[0] == 404
    assert not outbound


@pytest.mark.parametrize(
    "f,expected",
    [
        ({"team": None}, {ISSUE, OTHER}),
        ({"title": None, "number": {"eq": 1}}, {ISSUE}),
        ({"team": {"id": None}}, {ISSUE, OTHER}),
        ({"title": {"contains": None}}, {ISSUE, OTHER}),
        ({"and": None, "or": None}, {ISSUE, OTHER}),
        ({"and": [], "or": []}, {ISSUE, OTHER}),
        ({"title": {"eq": None}}, set()),
        ({"number": {"eq": None}}, set()),
        ({"id": {"eq": None}}, set()),
        ({"team": {"id": {"eq": None}}}, set()),
        ({"state": {"id": {"eq": None}}}, set()),
        ({"or": [{"number": {"eq": 9}}, {}]}, set()),
        ({"or": [{}, {"number": {"eq": 1}}]}, {ISSUE}),
        ({"or": [{"number": {"eq": 9}}, {"title": None, "team": None}, {"and": []}, {"or": None}]}, set()),
        ({"or": [{"number": {"eq": 9}}, {"or": [{"number": {"eq": 9}}, {}]}]}, set()),
        ({"or": [{}, {}]}, {ISSUE, OTHER}),
        ({"or": [{"number": {"eq": 9}}, {"or": [{}, {}]}]}, {ISSUE, OTHER}),
        ({"or": [{"number": {"eq": 9}}, {"and": [{}]}]}, {ISSUE, OTHER}),
        ({"or": [{"number": {"eq": 9}}, {"state": {}}]}, {ISSUE, OTHER}),
        ({"team": {"or": [{"key": {"eq": "NOPE"}}, {}]}}, set()),
        ({"state": {"or": [{"type": {"eq": "bogus"}}, {"team": None}]}}, set()),
        ({"state": {"team": {"or": [{"key": {"eq": "NOPE"}}, {"or": []}]}}}, set()),
    ],
)
def test_null_inputs_and_empty_branches_are_ignored_and_eq_null_tests_for_null_like_linear(linear, f, expected):
    http, token, run = linear
    status, reply = gql(http, token, FILTER, {"f": f})
    assert status == 200 and {node["id"] for node in reply["data"]["issues"]["nodes"]} == expected


LIVE_INVALID = [
    (
        {"team": {"id": {"eq": "not-a-uuid"}}},
        '{"code": "INVALID_INPUT", "validationErrors": [{"target": {"team": {"id": {"eq": "not-a-uuid"}}}, "value": {"id": {"eq": "not-a-uuid"}}, "property": "team", "children": [{"target": {"id": {"eq": "not-a-uuid"}}, "value": {"eq": "not-a-uuid"}, "property": "id", "children": [{"target": {"eq": "not-a-uuid"}, "value": "not-a-uuid", "property": "eq", "children": [], "constraints": {"isUuid": "eq must be a UUID"}}]}]}], "type": "invalid input", "userError": true}',
    ),
    (
        {"number": {"eq": 1.5}},
        '{"code": "INVALID_INPUT", "validationErrors": [{"target": {"number": {"eq": 1.5}}, "value": {"eq": 1.5}, "property": "number", "children": [], "constraints": {"isPositiveIntegerComparator": "number comparisons must use positive integers."}}], "type": "invalid input", "userError": true, "userPresentableMessage": "number comparisons must use positive integers."}',
    ),
    (
        {"number": {"eq": 2147483648}},
        '{"code": "INVALID_INPUT", "validationErrors": [{"target": {"number": {"eq": 2147483648}}, "value": {"eq": 2147483648}, "property": "number", "children": [{"target": {"eq": 2147483648}, "value": 2147483648, "property": "eq", "children": [], "constraints": {"max": "eq must not be greater than 2147483647"}}]}], "type": "invalid input", "userError": true}',
    ),
    (
        {"number": {"eq": 0}, "id": {"eq": "nope"}},
        '{"code": "INVALID_INPUT", "validationErrors": [{"target": {"id": {"eq": "nope"}, "number": {"eq": 0}}, "value": {"eq": "nope"}, "property": "id", "children": [{"target": {"eq": "nope"}, "value": "nope", "property": "eq", "children": [], "constraints": {"isUUIDOrIssueIdentifier": "eq must be either a valid UUID or issue identifier (e.g. \\"TEAM-123\\")"}}, {"target": {"eq": "nope"}, "value": "nope", "property": "eq", "children": [], "constraints": {"isUUIDOrIssueIdentifier": "eq must be either a valid UUID or issue identifier (e.g. \\"TEAM-123\\")"}}]}, {"target": {"id": {"eq": "nope"}, "number": {"eq": 0}}, "value": {"eq": 0}, "property": "number", "children": [], "constraints": {"isPositiveIntegerComparator": "number comparisons must use positive integers."}}], "type": "invalid input", "userError": true}',
    ),
    (
        {"or": [{"number": {"eq": 0}}, {"team": {"id": {"eq": "x"}}}]},
        '{"code": "INVALID_INPUT", "validationErrors": [{"target": {"or": [{"number": {"eq": 0}}, {"team": {"id": {"eq": "x"}}}]}, "value": [{"number": {"eq": 0}}, {"team": {"id": {"eq": "x"}}}], "property": "or", "children": [{"target": [{"number": {"eq": 0}}, {"team": {"id": {"eq": "x"}}}], "value": {"number": {"eq": 0}}, "property": "0", "children": [{"target": {"number": {"eq": 0}}, "value": {"eq": 0}, "property": "number", "children": [], "constraints": {"isPositiveIntegerComparator": "number comparisons must use positive integers."}}]}, {"target": [{"number": {"eq": 0}}, {"team": {"id": {"eq": "x"}}}], "value": {"team": {"id": {"eq": "x"}}}, "property": "1", "children": [{"target": {"team": {"id": {"eq": "x"}}}, "value": {"id": {"eq": "x"}}, "property": "team", "children": [{"target": {"id": {"eq": "x"}}, "value": {"eq": "x"}, "property": "id", "children": [{"target": {"eq": "x"}, "value": "x", "property": "eq", "children": [], "constraints": {"isUuid": "eq must be a UUID"}}]}]}]}]}], "type": "invalid input", "userError": true}',
    ),
]


@pytest.mark.parametrize("f,extensions", LIVE_INVALID)
def test_invalid_comparator_values_fail_validation_like_linear(linear, f, extensions):
    http, token, run = linear
    status, reply = gql(http, token, FILTER, {"f": f})
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["path"]) == ("Argument Validation Error", ["issues"])
    assert json.dumps(error["extensions"], sort_keys=True) == json.dumps(json.loads(extensions), sort_keys=True)


MAX = "ffffffff-ffff-ffff-ffff-ffffffffffff"
V1, V7 = "a0000000-0000-1000-8000-000000000000", "a0000000-0000-7000-8000-000000000000"


@pytest.mark.parametrize(
    "f,valid",
    [
        ({"id": {"eq": "a-1"}}, True),
        ({"id": {"eq": "1-1"}}, True),
        ({"id": {"eq": "ACME-0"}}, True),
        ({"id": {"eq": "ABCDEFG-999999999"}}, True),
        ({"id": {"eq": V1.upper()}}, True),
        ({"id": {"eq": "ACME-01"}}, False),
        ({"id": {"eq": "ABCDEFGH-1"}}, False),
        ({"id": {"eq": "ZZZ-1000000000"}}, False),
        ({"id": {"eq": " ACME-1"}}, False),
        ({"id": {"eq": ""}}, False),
        ({"id": {"eq": NIL}}, False),
        ({"id": {"eq": V7}}, False),
        ({"team": {"id": {"eq": NIL}}}, True),
        ({"team": {"id": {"eq": MAX}}}, True),
        ({"state": {"team": {"id": {"eq": V7}}}}, True),
        ({"team": {"id": {"eq": "a0000000-0000-9000-8000-000000000000"}}}, False),
        ({"team": {"id": {"eq": "ACME"}}}, False),
        ({"state": {"id": {"eq": "ACME-1"}}}, False),
        ({"team": {"and": [{"id": {"eq": "x"}}]}}, False),
        ({"number": {"eq": 2147483647}}, True),
        ({"number": {"eq": 1.0}}, True),
        ({"number": {"eq": -1}}, False),
    ],
)
def test_comparator_value_rules_match_linear(linear, f, valid):
    http, token, _ = linear
    status, reply = gql(http, token, FILTER, {"f": f})
    assert status == 200 and ("errors" not in reply) == valid, reply


def test_paging_arguments_are_checked_before_the_filter(linear):
    http, token, _ = linear
    [error] = gql(http, token, "{ issues(filter:{number:{eq:0}}, first:0){ nodes { id } } }")[1]["errors"]
    assert error["extensions"]["validationErrors"][0]["property"] == "first"


ZERO = "00000000-0000-4000-8000-000000000000"
V5, V6 = "a0000000-0000-5000-8000-000000000000", "a0000000-0000-6000-8000-000000000000"


MISSING_ISSUE, MISSING_TEAM = f'issue(id:"{ZERO}"){{ id }}', f'team(id:"{ZERO}"){{ id }}'


@pytest.mark.parametrize(
    "roots,message,path",
    [
        ([MISSING_ISSUE, "issues(first:0){ nodes { id } }"], "Argument Validation Error", ["issues"]),
        (["issues(first:0){ nodes { id } }", MISSING_ISSUE], "Argument Validation Error", ["issues"]),
        ([MISSING_TEAM, "teams(first:0){ nodes { id } }"], "Argument Validation Error", ["teams"]),
        ([MISSING_ISSUE, "issues(filter:{number:{eq:0}}, first:1){ nodes { id } }"], "Argument Validation Error", ["issues"]),
        ([MISSING_ISSUE, f'issues(first:1, after:"{ZERO}"){{ nodes {{ id }} }}'], "cursor not found", ["issues"]),
        ([f'teams(first:1, after:"{ZERO}"){{ nodes {{ id }} }}', "issues(first:0){ nodes { id } }"], "Argument Validation Error", ["issues"]),
        ([MISSING_ISSUE, "teams(first:1){ nodes { states(first:0){ nodes { id } } } }"], "Argument Validation Error", ["teams", "nodes", 0, "states"]),
        ([f'issue(id:"{ZERO}"){{ id comments(first:0){{ nodes {{ id }} }} }}'], "Entity not found: Issue", ["issue"]),
        ([MISSING_TEAM, MISSING_ISSUE], "Entity not found: Issue", ["issue"]),
    ],
)
def test_a_failing_query_reports_the_root_live_fails_first(linear, roots, message, path):
    http, token, _ = linear
    status, reply = gql(http, token, "{ " + " ".join(roots) + " }")
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["path"]) == (message, path)


@pytest.mark.parametrize("reverse", [False, True])
def test_a_failing_root_suppresses_absorbed_nullable_errors_like_linear(linear, reverse):
    http, token, _ = linear
    nullable = f'a:issue(id:"{ISSUE}"){{ id comments(first:1){{ nodes{{ id issue {{ comments(first:0){{ nodes{{ id }} }} }} }} }} }}'
    missing = f'b:issue(id:"{ZERO}"){{ id }}'
    roots = [missing, nullable] if reverse else [nullable, missing]
    status, reply = gql(http, token, "{ " + " ".join(roots) + " }")
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["path"]) == ("Entity not found: Issue", ["b"])


def test_query_roots_answer_in_document_order(linear):
    http, token, _ = linear
    reply = gql(http, token, f'{{ team(id:"{TEAM}"){{ id }} viewer {{ id }} issue(id:"ACME-1"){{ id }} teams {{ nodes {{ id }} }} }}')[1]
    assert list(reply["data"]) == ["team", "viewer", "issue", "teams"]


def paging_error(target, prop, constraints, user_message):
    return {
        "type": "invalid input",
        "code": "INVALID_INPUT",
        "userError": True,
        "userPresentableMessage": user_message,
        "validationErrors": [{"target": target, "value": target[prop], "property": prop, "children": [], "constraints": constraints}],
    }


@pytest.mark.parametrize(
    "query,path,extensions",
    [
        ("{ issues(first:0){ nodes { id } } }", ["issues"], paging_error({"first": 0}, "first", {"min": "first must not be less than 1"}, "first must not be less than 1.")),
        ("{ teams(first:251){ nodes { id } } }", ["teams"], paging_error({"first": 251}, "first", {"max": "first must not be greater than 250"}, "first must not be greater than 250.")),
        (
            '{ issue(id:"ACME-1"){ comments(first:1, after:"garbage"){ nodes { id } } } }',
            ["issue", "comments"],
            paging_error({"first": 1, "after": "garbage"}, "after", {"customValidation": "after is not a valid pagination cursor identifier"}, "after is not a valid pagination cursor identifier."),
        ),
        (
            f'{{ issues(after:"{ZERO}"){{ nodes {{ id }} }} }}',
            ["issues"],
            paging_error({"after": ZERO}, "after", {"CannotUseWithoutAny": "after cannot be used without at least one of first."}, "after cannot be used without at least one of first."),
        ),
        (
            '{ issues(first:null, after:"garbage"){ nodes { id } } }',
            ["issues"],
            paging_error({"after": "garbage", "first": None}, "after", {"customValidation": "after is not a valid pagination cursor identifier"}, "after is not a valid pagination cursor identifier."),
        ),
        ("{ issues(first:0, after:null){ nodes { id } } }", ["issues"], paging_error({"after": None, "first": 0}, "first", {"min": "first must not be less than 1"}, "first must not be less than 1.")),
        (
            f'{{ issues(first:1, after:"{V6}"){{ nodes {{ id }} }} }}',
            ["issues"],
            paging_error({"after": V6, "first": 1}, "after", {"customValidation": "after is not a valid pagination cursor identifier"}, "after is not a valid pagination cursor identifier."),
        ),
    ],
)
def test_paging_arguments_fail_validation_like_linear(linear, query, path, extensions):
    http, token, _ = linear
    status, reply = gql(http, token, query)
    assert status == 200 and reply["data"] is None
    [error] = reply["errors"]
    assert (error["message"], error["path"], error["extensions"]) == ("Argument Validation Error", path, extensions)


def test_execution_errors_answer_200_with_linear_extensions(linear):
    http, token, run = linear
    status, reply = gql(http, token, f'{{ teams(first:1, after:"{ZERO.upper()}"){{ nodes {{ id }} }} }}')
    assert status == 200 and reply["data"] is None
    assert reply["errors"][0]["message"] == "cursor not found"
    assert reply["errors"][0]["extensions"] == {"type": "invalid input", "code": "INPUT_ERROR", "statusCode": 400, "userError": True, "userPresentableMessage": f"Could not find cursor '{ZERO}'."}
    status, reply = gql(http, token, f'{{ viewer {{ id }} issue(id:"{ZERO}"){{ id }} }}')
    assert status == 200 and reply["data"] is None and reply["errors"][0]["extensions"]["userPresentableMessage"] == "Could not find referenced Issue."


HTTP_400 = {"status": 400, "headers": {}}
BAD_REQUEST = {"code": "BAD_REQUEST", "type": "graphql error", "userError": True, "http": HTTP_400}
EMPTY_QUERY = {"code": "INVALID_INPUT", "type": "invalid input", "userError": True, "http": HTTP_400}
NO_BODY = "POST body missing, invalid Content-Type, or JSON object has no keys."
NO_QUERY = "GraphQL operations must contain a non-empty `query` or a `persistedQuery` extension."
VARIABLE = "query($id:String!){ issue(id:$id){ id } }"
ENCODED_VARIABLES = "`variables` in a POST body should be provided as an object, not a recursively JSON-encoded string."
CSRF = (
    "This operation has been blocked as a potential Cross-Site Request Forgery (CSRF). Please either specify a 'content-type' header "
    "(with a type that is not one of application/x-www-form-urlencoded, multipart/form-data, text/plain) or provide a non-empty value "
    "for one of the following headers: x-apollo-operation-name, apollo-require-preflight\n"
)


def no_operation(user_message):
    return {"code": "INPUT_ERROR", "type": "invalid input", "statusCode": 400, "userError": True, "userPresentableMessage": user_message, "http": {"status": 400}}


@pytest.mark.parametrize(
    "body,message,extensions",
    [
        (None, NO_BODY, BAD_REQUEST),
        ({}, NO_BODY, BAD_REQUEST),
        ([{"query": "{ viewer { id } }"}], "Operation batching disabled.", BAD_REQUEST),
        ({"query": 5}, "GraphQL queries must be strings.", BAD_REQUEST),
        ({"query": "{ viewer { id } }", "variables": []}, "`variables` in a POST body must be an object if provided.", BAD_REQUEST),
        ({"query": "{ viewer { id } }", "variables": "[]"}, "`variables` in a POST body must be an object if provided.", BAD_REQUEST),
        ({"query": "{ viewer { id } }", "variables": ""}, ENCODED_VARIABLES, BAD_REQUEST),
        ({"query": "{ viewer { id } }", "variables": "not-json"}, ENCODED_VARIABLES, BAD_REQUEST),
        ({"query": "{ viewer { id } }", "operationName": 5}, "`operationName` in a POST body must be a string if provided.", BAD_REQUEST),
        ({"query": ""}, NO_QUERY, EMPTY_QUERY),
        ({"query": None}, NO_QUERY, EMPTY_QUERY),
        ({"query": "{ viewer { } }"}, 'Syntax Error: Expected Name, found "}".', {**BAD_REQUEST, "code": "GRAPHQL_PARSE_FAILED"}),
        ({"query": "{ issue { id } }"}, 'Field "issue" argument "id" of type "String!" is required, but it was not provided.', {**BAD_REQUEST, "code": "GRAPHQL_VALIDATION_FAILED"}),
        ({"query": "{ viewer { id } } fragment F on User { id }"}, 'Fragment "F" is never used.', {**BAD_REQUEST, "code": "GRAPHQL_VALIDATION_FAILED"}),
        ({"query": VARIABLE}, 'Variable "$id" of required type "String!" was not provided.', {"code": "BAD_USER_INPUT", "type": "graphql error", "userError": True}),
        (
            {"query": VARIABLE, "variables": {"id": 5}},
            'Variable "$id" got invalid value 5; String cannot represent a non string value: 5',
            {"code": "BAD_USER_INPUT", "type": "graphql error", "userError": True},
        ),
        ({"query": "query A { viewer { id } } query B { viewer { id } }"}, "operation does not exist", no_operation("The operation does not exist on the query.")),
        ({"query": "query A { viewer { id } }", "operationName": ""}, "operation does not exist", no_operation("The operation does not exist on the query.")),
        ({"query": "{ viewer { id } }", "operationName": "Wrong"}, "operation does not exist", no_operation("The operation 'Wrong' does not exist on the query.")),
    ],
)
def test_request_errors_answer_400_without_data(linear, body, message, extensions):
    http, token, run = linear
    status, reply = raw(http, "/graphql", token, body, method="POST", headers={"Host": "api.linear.app"})[:2]
    assert status == 400 and "data" not in reply
    assert [(error["message"], error["extensions"]) for error in reply["errors"]] == [(message, extensions)]


def test_extra_request_keys_are_ignored_and_encoded_variables_are_parsed(linear):
    http, token, run = linear
    assert gql(http, token, "{ viewer { id } }", extensions={}, foo=1) == (200, {"data": {"viewer": {"id": build()["viewerId"]}}})
    body = {"query": VARIABLE, "variables": json.dumps({"id": "ACME-1"})}
    assert raw(http, "/graphql", token, body, headers={"Host": "api.linear.app"})[:2] == (200, {"data": {"issue": {"id": ISSUE}}})


@pytest.mark.parametrize(
    "headers,message",
    [
        ({"Content-Type": ""}, CSRF),
        ({"Content-Type": "text/plain"}, CSRF),
        ({"Content-Type": "application/x-www-form-urlencoded"}, CSRF),
        ({"Content-Type": "application/graphql+json"}, NO_BODY),
        ({"Content-Type": "text/plain", "apollo-require-preflight": "true"}, NO_BODY),
        ({"Content-Type": "APPLICATION/JSON; charset=utf-8"}, None),
    ],
)
def test_content_type_is_checked_like_linear(linear, headers, message):
    http, token, run = linear
    status, reply = raw(http, "/graphql", token, {"query": "{ viewer { id } }"}, headers={"Host": "api.linear.app", **headers})[:2]
    if message is None:
        assert status == 200 and reply["data"]["viewer"]
    else:
        assert (status, reply) == (400, {"errors": [{"message": message, "extensions": BAD_REQUEST}]})


FILTER = "query($f:IssueFilter){ issues(filter:$f){ nodes { id } } }"


@pytest.mark.parametrize(
    "query,variables,code",
    [
        ("{ viewer { bogusField } }", {}, "GRAPHQL_VALIDATION_FAILED"),
        ("{ bogusRoot { id } }", {}, "GRAPHQL_VALIDATION_FAILED"),
        ('{ issue(id:"ACME-1", bogusArg:1){ id } }', {}, "GRAPHQL_VALIDATION_FAILED"),
        ('{ issues(filter:{identifier:{eq:"ACME-1"}}){ nodes { id } } }', {}, "GRAPHQL_VALIDATION_FAILED"),
        ("query($b:BogusType){ viewer { id } }", {}, "GRAPHQL_VALIDATION_FAILED"),
        (FILTER, {"f": {"bogus": {"eq": 1}}}, "BAD_USER_INPUT"),
        (FILTER, {"f": {"number": {"contains": 1}}}, "BAD_USER_INPUT"),
    ],
)
def test_names_live_also_lacks_are_client_errors_not_gaps(linear, query, variables, code):
    http, token, run = linear
    status, reply = gql(http, token, query, variables)
    assert status == 400 and "data" not in reply
    assert {error["extensions"]["code"] for error in reply["errors"]} == {code}


CREATE = "mutation($i:IssueCreateInput!){ issueCreate(input:$i){ success } }"


@pytest.mark.parametrize(
    "query,variables,code,typo",
    [
        ('{ issue(id:"ACME-1"){ priority bogusField123 } }', {}, "GRAPHQL_VALIDATION_FAILED", "bogusField123"),
        (FILTER, {"f": {"priority": {"eq": 1}, "bogusField123": {"eq": 1}}}, "BAD_USER_INPUT", "bogusField123"),
        (CREATE, {"i": {"teamId": TEAM, "title": "x", "priority": 1, "bogusField123": 1}}, "BAD_USER_INPUT", "bogusField123"),
        (f'mutation {{ issueCreate(input:{{teamId:"{TEAM}",title:"x"}}){{ issue {{ priority bogusField123 }} }} }}', {}, "GRAPHQL_VALIDATION_FAILED", "bogusField123"),
        ("query($o:PaginationOrderBy){ viewer { id } }", {}, "GRAPHQL_VALIDATION_FAILED", "$o"),
    ],
)
def test_a_typo_next_to_an_unserved_linear_name_reports_only_the_typo_like_linear(linear, query, variables, code, typo):
    http, token, run = linear
    before = copy.deepcopy(run.world)
    status, reply = gql(http, token, query, variables)
    assert status == 400 and "data" not in reply
    [error] = reply["errors"]
    assert error["extensions"]["code"] == code and typo in error["message"]
    assert run.world == before


def test_lookups_ignore_case_and_accept_keys_and_identifiers_like_linear(store, http):
    token = seed(http, build_lettered())["run_token"]
    issue, team, todo = lettered(ISSUE), lettered(TEAM), lettered(TODO)
    for key in (issue.upper(), "acme-1", "aCmE-1"):
        assert gql(http, token, "query($id:String!){ issue(id:$id){ id } }", {"id": key}) == (200, {"data": {"issue": {"id": issue}}})
    for key in (team.upper(), "ACME", "acme"):
        assert gql(http, token, "query($id:String!){ team(id:$id){ id } }", {"id": key}) == (200, {"data": {"team": {"id": team}}})
    assert gql(http, token, "query($id:String!){ team(id:$id){ id } }", {"id": "ACME-1"})[1]["errors"][0]["message"] == "Entity not found: Team"
    for f in ({"id": {"eq": issue.upper()}}, {"id": {"eq": "acme-1"}}, {"team": {"id": {"eq": team.upper()}}, "number": {"eq": 1}}, {"state": {"id": {"eq": todo.upper()}}, "number": {"eq": 1}}):
        assert gql(http, token, FILTER, {"f": f}) == (200, {"data": {"issues": {"nodes": [{"id": issue}]}}}), f


def paging_world():
    world = build()
    issue = {"teamId": TEAM, "title": "Paged", "creatorId": USER}
    world["issues"] = [
        {**issue, "id": f"50000000-0000-4000-8000-00000000000{day}", "number": day, "stateId": TODO if day in (5, 4, 2) else DONE, "createdAt": f"2025-12-0{day}T00:00:00.000Z"} for day in range(1, 7)
    ]
    world["comments"] = []
    return world


def test_after_cursor_is_a_position_in_the_issue_order_like_linear(store, http):
    token = seed(http, paging_world())["run_token"]
    query = "query($f:IssueFilter,$after:String){ issues(filter:$f, first:10, after:$after){ nodes { number } pageInfo { hasPreviousPage } } }"
    todo = {"state": {"id": {"eq": TODO}}}
    for cursor_day, numbers in ((6, [5, 4, 2]), (5, [4, 2]), (3, [2]), (1, [])):
        status, reply = gql(http, token, query, {"f": todo, "after": f"50000000-0000-4000-8000-00000000000{cursor_day}"})
        assert status == 200 and reply["data"]["issues"] == {"nodes": [{"number": n} for n in numbers], "pageInfo": {"hasPreviousPage": False}}, cursor_day
    status, reply = gql(http, token, query, {"after": COMMENT})
    assert status == 200 and reply["errors"][0]["message"] == "cursor not found"


def test_paging_a_state_filter_while_moving_each_issue_out_of_it(store, http):
    token = seed(http, paging_world())["run_token"]
    page = "query($after:String,$todo:ID!){ issues(filter:{state:{id:{eq:$todo}}}, first:1, after:$after){ nodes { id number } pageInfo { hasNextPage endCursor } } }"
    move = "mutation($id:String!,$state:String!){ issueUpdate(id:$id, input:{stateId:$state}){ success } }"
    seen, after = [], None
    while True:
        status, reply = gql(http, token, page, {"after": after, "todo": TODO})
        assert status == 200 and "errors" not in reply, reply
        issues = reply["data"]["issues"]
        for node in issues["nodes"]:
            seen.append(node["number"])
            assert gql(http, token, move, {"id": node["id"], "state": DONE})[1]["data"]["issueUpdate"]["success"]
        if not issues["pageInfo"]["hasNextPage"]:
            break
        after = issues["pageInfo"]["endCursor"]
    assert seen == [5, 4, 2]


def test_rows_the_run_creates_page_and_null_first_takes_the_default_like_linear(linear):
    http, token, _ = linear
    created = make_issue(http, token)[1]["data"]["issueCreate"]["issue"]["id"]
    noted = comment(http, token)[1]["data"]["commentCreate"]["comment"]["id"]
    pager = "query($first:Int,$after:String){ issues(first:$first, after:$after){ nodes { id } pageInfo { endCursor } } }"
    first = gql(http, token, pager, {"first": 1})[1]["data"]["issues"]
    assert first["pageInfo"]["endCursor"] == created
    assert gql(http, token, pager, {"first": None, "after": created})[1]["data"]["issues"]["nodes"] == [{"id": OTHER}, {"id": ISSUE}]
    assert gql(http, token, f'{{ issues(first:null, after:"{OTHER}"){{ nodes {{ id }} }} }}')[1]["data"]["issues"]["nodes"] == [{"id": ISSUE}]
    comments = 'query($after:String){ issue(id:"ACME-1"){ comments(first:1, after:$after){ nodes { id } pageInfo { endCursor } } } }'
    assert gql(http, token, comments)[1]["data"]["issue"]["comments"]["pageInfo"]["endCursor"] == noted
    assert gql(http, token, comments, {"after": noted})[1]["data"]["issue"]["comments"]["nodes"] == [{"id": COMMENT}]
    for query, variables in (
        ("query($first:Int,$after:String){ teams(first:$first, after:$after){ nodes { id } } }", {"first": None, "after": V5}),
        (f'{{ issue(id:"ACME-1"){{ labels(first:null, after:"{V5.upper()}"){{ nodes {{ id }} }} }} }}', None),
    ):
        status, reply = gql(http, token, query, variables)
        assert status == 200 and reply["errors"][0]["message"] == "cursor not found", reply


def test_values_serialize_like_linear(store, http):
    world = build()
    world["urlKey"] = "globex"
    world["now"] = "2026-01-02T03:04:05+00:00"
    world["issues"][0].update(title="Don't break: the widgets’ API (v2)!", createdAt="2025-12-01T08:30:00Z")
    world["issues"][1]["title"] = "A long title " + "that keeps going " * 4 + "past the cut"
    world["comments"][0]["createdAt"] = "2025-12-01T08:31:00.5+00:00"
    token = seed(http, world)["run_token"]
    read = "query($id:String!){ issue(id:$id){ number url createdAt updatedAt comments { nodes { url createdAt } } } }"
    status, reply = gql(http, token, read, {"id": ISSUE})
    issue = reply["data"]["issue"]
    assert status == 200 and type(issue["number"]) is int
    assert (issue["createdAt"], issue["updatedAt"], issue["comments"]["nodes"][0]["createdAt"]) == ("2025-12-01T08:30:00.000Z",) * 2 + ("2025-12-01T08:31:00.500Z",)
    assert re.fullmatch(r"https?://[^/]+/globex/issue/ACME-1/dont-break-the-widgets-api-v2", issue["url"]), issue["url"]
    assert issue["comments"]["nodes"][0]["url"] == issue["url"] + "#comment-60000000"
    assert gql(http, token, "query($id:String!){ issue(id:$id){ url } }", {"id": OTHER})[1]["data"]["issue"]["url"].endswith(
        "/ACME-2/a-long-title-that-keeps-going-that-keeps-going-that-keeps-going-that"
    )
    update = "mutation($id:String!,$state:String!){ issueUpdate(id:$id, input:{stateId:$state}){ lastSyncId issue { number } } }"
    created = gql(http, token, 'mutation($team:String!){ issueCreate(input:{teamId:$team, title:"New"}){ lastSyncId issue { number createdAt } } }', {"team": TEAM})[1]["data"]["issueCreate"]
    updated = gql(http, token, update, {"id": ISSUE, "state": DONE})[1]["data"]["issueUpdate"]
    assert gql(http, token, update, {"id": ISSUE, "state": TEAM})[1]["errors"]
    commented = gql(http, token, 'mutation($issue:String!){ commentCreate(input:{issueId:$issue, body:"Hi"}){ lastSyncId comment { createdAt } } }', {"issue": ISSUE})[1]["data"]["commentCreate"]
    assert type(created["issue"]["number"]) is int and type(updated["issue"]["number"]) is int
    assert created["issue"]["createdAt"] == commented["comment"]["createdAt"] == "2026-01-02T03:04:05.000Z"
    synced = [payload["lastSyncId"] for payload in (created, updated, commented)]
    assert all(type(value) is int for value in synced) and synced == sorted(set(synced))


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Release v1.2.3: foo/bar & baz", "release-v123-foobar-and-baz"),
        ("Pay $50 for 100% - now", "pay-dollar50-for-100percent-now"),
        ("snake_case—em–en -dash", "snake-case-em-en-dash"),
        ('foo / bar, a+b (x) "q" #1 @me', "foo-bar-ab-x-q-1-me"),
        ("Grüße café naïve", "grusse-cafe-naive"),
        ("🚀 日本語 café — em–en_under", "日本語-cafe-em-en-under"),
        ("word_" * 20, "word-" * 13 + "word"),
    ],
)
def test_url_slugs_follow_linears_rule(linear, title, expected):
    http, token, _ = linear
    issue = make_issue(http, token, title)[1]["data"]["issueCreate"]["issue"]
    read = "query($id:String!){ issue(id:$id){ url comments { nodes { url } } } }"
    noted = comment(http, token, issueId=issue["id"])[1]["data"]["commentCreate"]["comment"]["id"]
    reply = gql(http, token, read, {"id": issue["id"]})[1]["data"]["issue"]
    assert reply["url"].endswith(f"/issue/{issue['identifier']}/{expected}"), reply["url"]
    assert reply["comments"]["nodes"] == [{"url": f"{reply['url']}#comment-{noted[:8]}"}]


def test_empty_state_id_is_rejected_rather_than_defaulted(linear):
    http, token, run = linear
    before = copy.deepcopy(run.world)
    status, reply = make_issue(http, token, stateId="")
    assert status == 200 and reply["errors"] and run.world == before
