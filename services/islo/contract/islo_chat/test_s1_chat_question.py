"""S1: the chat posts one clarifying question on its own run, which has no line (`islo api -X POST .../questions --input -`). A write.

On `real` this needs an approved scratch chat whose manager is the caller; without one the test fails closed (WRITE_NOT_APPROVED).
"""

import json

from contract.islo_chat.conftest import source_grounded

pytestmark = source_grounded(
    "src/line_conversation/services/questions.py:ask_question",
    "src/factory/services/messages.py:record_line_question",
    "src/line_conversation/router.py:ask_scoped_line_run_question (201)",
)

QUESTION = {
    "id": "target",
    "kind": "single_choice",
    "prompt": "Which target?",
    "options": [{"id": "pr", "label": "A pull request", "recommended": True}, {"id": "branch", "label": "A branch"}],
}


def ask_question(target, run, body):
    return target.islo("api", "-X", "POST", f"/factories/{target.factory_id()}/line-runs/{run}/questions", "--input", "-", stdin=json.dumps(body))


def test_s1_a_question_on_the_chat_is_recorded_and_the_chat_keeps_running(target):
    chat = target.write("chat_run")
    before = target.run(chat)["status"]
    result = ask_question(target, chat, {"briefing": "Choose what to fix.", "questions": [QUESTION]})
    assert result.code == 0, result.stderr.strip()[:300]
    item = result.json()
    assert {"id", "at", "questions", "workflow_run_id"} <= set(item) and item["workflow_run_id"]
    assert item.get("stage_name") is None and item["questions"][0]["id"] == "target"
    timeline = target.events(chat)
    asked = [e for e in timeline if e["event_type"] == "question_asked" and e["id"] == item["id"]]
    assert len(asked) == 1, "a separate read finds the question"
    assert asked[0]["payload"]["actor"]["kind"] == "manager"
    assert [q["id"] for q in asked[0]["payload"]["questions"]] == ["target"]
    assert "stopped" not in [e["event_type"] for e in timeline], "a chat with no line is not stopped to wait for the answer"
    detail = target.run(chat)
    assert (detail["status"], detail["line_name"]) == (before, None) and before == "running"
