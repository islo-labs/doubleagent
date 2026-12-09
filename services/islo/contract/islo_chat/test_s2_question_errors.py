"""S2: a malformed or misdirected question is web-api's error and changes nothing; the same batch twice records one question. A write.

On `real` this needs an approved scratch chat; without one the tests fail closed (WRITE_NOT_APPROVED).
"""

import json

import pytest

from contract.islo_chat.conftest import api_error, source_grounded
from contract.islo_chat.test_s1_chat_question import QUESTION, ask_question

pytestmark = source_grounded(
    "src/factory/services/messages.py:record_line_question",
    "src/lines/services/authorization.py:controllable_line_run_for_update",
    "src/line_conversation/router.py:ask_scoped_line_run_question (201)",
    "src/line_conversation/schemas.py:LineRunQuestionCreate",
)

MISSING = "00000000-0000-4000-8000-00000000dead"


def nine_options():
    return {**QUESTION, "options": [{"id": f"o{i}", "label": f"Option {i}"} for i in range(9)]}


CASES = [
    ("string-question", {"questions": ["Which target?"]}, 400, "INVALID_INPUT", None),
    ("text-kind", {"questions": [{**QUESTION, "kind": "text"}]}, 422, "VALIDATION_ERROR", "questions.0.kind: Input should be 'single_choice' or 'multi_choice'"),
    ("nine-options", {"questions": [nine_options()]}, 422, "VALIDATION_ERROR", "questions.0.options: List should have at most 8 items after validation, not 9"),
    (
        "duplicate-option-ids",
        {"questions": [{**QUESTION, "options": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]}]},
        422,
        "VALIDATION_ERROR",
        "questions.0: Value error, Option ids must be unique",
    ),
    ("stage-on-chat", {"questions": [QUESTION], "stage_name": "review"}, 422, "VALIDATION_ERROR", "Tenant agent chats have no stages"),
]


def post(target, run, body):
    return target.islo("api", "--include", "-X", "POST", f"/factories/{target.factory_id()}/line-runs/{run}/questions", "--input", "-", stdin=json.dumps(body))


@pytest.mark.parametrize(("body", "status", "code", "hint"), [case[1:] for case in CASES], ids=[case[0] for case in CASES])
def test_s2_a_rejected_question_is_web_apis_error_and_changes_nothing(target, body, status, code, hint):
    chat = target.write("chat_run")
    before = (target.run(chat)["status"], [e["id"] for e in target.events(chat)])
    got, error = api_error(post(target, chat, body))
    assert (got, error["code"]) == (status, code)
    if hint:
        assert error["hint"] == hint
    assert (target.run(chat)["status"], [e["id"] for e in target.events(chat)]) == before


def test_s2_the_body_is_checked_before_the_run_and_the_run_before_the_stage(target):
    chat = target.write("chat_run")
    assert api_error(post(target, MISSING, {"questions": ["Which target?"]}))[0] == 400
    assert api_error(post(target, MISSING, {"questions": [QUESTION], "stage_name": "review"}))[1]["code"] == "RESOURCE_NOT_FOUND"
    status, error = api_error(post(target, "not-a-run", {"questions": [QUESTION]}))
    assert (status, error["code"]) == (422, "VALIDATION_ERROR") and error["hint"].startswith("path.run_id: Input should be a valid UUID")
    assert target.run(chat)["status"] == "running"


def test_s2_the_same_batch_twice_returns_the_first_question(target):
    chat = target.write("chat_run")
    body = {"questions": [{**QUESTION, "id": "repeat"}]}
    first = ask_question(target, chat, body)
    assert first.code == 0, first.stderr.strip()[:300]
    count = len(target.events(chat))
    again = ask_question(target, chat, body)
    assert again.code == 0 and again.json()["id"] == first.json()["id"]
    assert len(target.events(chat)) == count


def test_s2_a_cancelled_chat_still_takes_a_question_but_a_cancelled_line_run_does_not(target):
    chat, run = target.write("cancelled_chat"), target.write("cancelled_run")
    result = ask_question(target, chat, {"questions": [QUESTION]})
    assert result.code == 0, result.stderr.strip()[:300]
    assert target.run(chat)["status"] == "cancelled"
    status, error = api_error(post(target, run, {"questions": [QUESTION]}))
    assert (status, error["code"]) == (409, "INVALID_REQUEST")
