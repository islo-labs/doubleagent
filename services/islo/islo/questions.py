"""`POST .../line-runs/{run}/questions` as web-api validates and records it, at the ref `delegator-eval/WEB_API_REF` pins.

Request: `LineRunQuestionCreate` (`src/line_conversation/schemas.py`) over `LineChoiceQuestion` and `QuestionOption`
(`src/schemas/line_questions.py`). Event: `QuestionAskedPayload.new_event_payload` (`src/lines/services/events.py`).
Reply: `QuestionItem`. Errors are what FastAPI's validation handler renders (`src/api.py`): a hint of `loc: message` problems
joined by `; `, with pydantic's wording, and code `INVALID_INPUT` instead of `VALIDATION_ERROR` for the legacy string format.
"""

from __future__ import annotations

from typing import Any

from islo.errors import IsloError

MAX_QUESTIONS = 10
MAX_OPTIONS = 8
MAX_BRIEFING = 4000
KINDS = ("single_choice", "multi_choice")
TRUE, FALSE = {"1", "on", "t", "true", "y", "yes"}, {"0", "off", "f", "false", "n", "no"}
LEGACY = "String questions are no longer supported. Send question objects with kind single_choice or multi_choice and 1 to 8 explicit options. Other is added automatically."

Problems = list[tuple[str, str]]


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def string(value: Any, loc: str, problems: Problems, minimum: int = 0, maximum: int | None = None) -> str | None:
    if not isinstance(value, str):
        problems.append((loc, "Input should be a valid string"))
    elif len(value) < minimum:
        problems.append((loc, f"String should have at least {plural(minimum, 'character')}"))
    elif maximum is not None and len(value) > maximum:
        problems.append((loc, f"String should have at most {plural(maximum, 'character')}"))
    else:
        return value
    return None


def boolean(value: Any, loc: str, problems: Problems) -> bool | None:
    """Pydantic's lax bool: a bool, 0 or 1, or one of its yes/no words."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.lower() in TRUE | FALSE:
        return value.lower() in TRUE
    problems.append((loc, "Input should be a valid boolean, unable to interpret input" if isinstance(value, int | str) else "Input should be a valid boolean"))
    return None


def items(value: Any, loc: str, problems: Problems, maximum: int | None = None) -> list | None:
    """The list to validate item by item. A list over `maximum` is refused whole, before any item is looked at."""
    if not isinstance(value, list):
        problems.append((loc, "Input should be a valid list"))
    elif maximum is not None and len(value) > maximum:
        problems.append((loc, f"List should have at most {plural(maximum, 'item')} after validation, not {len(value)}"))
    else:
        return value
    return None


def at_least_one(found: list, loc: str, problems: Problems) -> None:
    if not found:
        problems.append((loc, "List should have at least 1 item after validation, not 0"))


def option(value: Any, loc: str, problems: Problems) -> dict | None:
    if not isinstance(value, dict):
        problems.append((loc, "Input should be a valid dictionary or object to extract fields from"))
        return None
    before = len(problems)
    found = {
        "id": string(value["id"], f"{loc}.id", problems, 1) if "id" in value else missing(f"{loc}.id", problems),
        "label": string(value["label"], f"{loc}.label", problems, 1) if "label" in value else missing(f"{loc}.label", problems),
        "selected": boolean(value["selected"], f"{loc}.selected", problems) if "selected" in value else False,
        "recommended": boolean(value["recommended"], f"{loc}.recommended", problems) if "recommended" in value else False,
    }
    return found if len(problems) == before else None


def missing(loc: str, problems: Problems) -> None:
    problems.append((loc, "Field required"))


def question(value: Any, loc: str, problems: Problems) -> dict | None:
    if not isinstance(value, dict):
        problems.append((loc, "Input should be a valid dictionary or object to extract fields from"))
        return None
    before = len(problems)
    found: dict[str, Any] = {"id": string(value["id"], f"{loc}.id", problems, 1) if "id" in value else missing(f"{loc}.id", problems)}
    if "kind" not in value:
        missing(f"{loc}.kind", problems)
    elif value["kind"] not in KINDS:
        problems.append((f"{loc}.kind", "Input should be 'single_choice' or 'multi_choice'"))
    else:
        found["kind"] = value["kind"]
    found["prompt"] = string(value["prompt"], f"{loc}.prompt", problems, 1) if "prompt" in value else missing(f"{loc}.prompt", problems)
    if "options" not in value:
        missing(f"{loc}.options", problems)
    elif (listed := items(value["options"], f"{loc}.options", problems, MAX_OPTIONS)) is not None:
        found["options"] = [option(o, f"{loc}.options.{i}", problems) for i, o in enumerate(listed)]
        at_least_one(found["options"], f"{loc}.options", problems)
    found["required"] = boolean(value["required"], f"{loc}.required", problems) if "required" in value else True
    if len(problems) != before:
        return None
    ids = [o["id"] for o in found["options"]]
    if len(ids) != len(set(ids)):
        problems.append((loc, "Value error, Option ids must be unique"))
    elif found["kind"] == "single_choice" and sum(o["selected"] for o in found["options"]) > 1:
        problems.append((loc, "Value error, Single-choice questions allow at most one selected option"))
    return found if len(problems) == before else None


def parse(body: dict) -> dict:
    """The validated body: `questions` (every field filled in), `stage_name`, `briefing`, `attempted` and `findings`. Raises the 400 or 422 web-api sends."""
    problems: Problems = []
    legacy = False
    found: dict[str, Any] = {}
    if "questions" not in body:
        missing("questions", problems)
    elif isinstance(body["questions"], list) and any(isinstance(q, str) for q in body["questions"]):
        legacy = True
        problems.append(("questions", LEGACY))
    elif (listed := items(body["questions"], "questions", problems, MAX_QUESTIONS)) is not None:
        found["questions"] = [question(q, f"questions.{i}", problems) for i, q in enumerate(listed)]
        at_least_one(found["questions"], "questions", problems)
    stage = body.get("stage_name")
    if stage is not None:
        string(stage, "stage_name", problems)
    briefing = body.get("briefing")
    if isinstance(briefing, str):
        briefing = briefing.strip()
    if briefing is not None:
        string(briefing, "briefing", problems, 1, MAX_BRIEFING)
    for name in ("attempted", "findings"):
        if name in body and (listed := items(body[name], name, problems)) is not None:
            for index, value in enumerate(listed):
                string(value, f"{name}.{index}", problems)
    problems += [(name, "Extra inputs are not permitted") for name in body if name not in ("questions", "stage_name", "briefing", "attempted", "findings")]
    if not problems and len({q["id"] for q in found["questions"]}) != len(found["questions"]):
        problems.append(("", "Value error, Question ids must be unique"))
    if problems:
        hint = "; ".join(f"{loc}: {message}" if loc else message for loc, message in problems)
        raise IsloError("INVALID_INPUT" if legacy else "VALIDATION_ERROR", hint=hint)
    return {**found, "stage_name": stage, "briefing": briefing, "attempted": body.get("attempted", []), "findings": body.get("findings", [])}


def compact(value: dict) -> dict:
    """A question as the event stores it: pydantic's `exclude_defaults` drops a false flag and a true `required`."""
    options = [{"id": o["id"], "label": o["label"], **({"selected": True} if o["selected"] else {}), **({"recommended": True} if o["recommended"] else {})} for o in value["options"]]
    return {"id": value["id"], "kind": value["kind"], "prompt": value["prompt"], "options": options, **({} if value["required"] else {"required": False})}


def event_payload(asked: dict, actor: dict) -> dict:
    """The `question_asked` payload: the actor, the questions, the stage and one briefing (`attempted` and `findings` fold into it)."""
    notes = [f"## {heading}\n\n" + "\n".join(f"- {value}" for value in asked[key]) for key, heading in (("attempted", "What was attempted"), ("findings", "Findings")) if asked[key]]
    briefing = "\n\n".join(part for part in (asked["briefing"], "\n\n".join(notes) or None) if part)
    return {
        "actor": actor,
        "questions": [compact(q) for q in asked["questions"]],
        **({} if asked["stage_name"] is None else {"stage_name": asked["stage_name"]}),
        **({"briefing": briefing} if briefing else {}),
    }


def item(event: dict, asked: dict) -> dict:
    """The `QuestionItem` reply for a recorded `question_asked` event."""
    payload = event["payload"]
    return {
        "workflow_run_id": payload["actor"].get("workflow_run_id"),
        "answer_message": None,
        **({"briefing": payload["briefing"]} if payload.get("briefing") else {}),
        "kind": "question",
        "id": event["id"],
        "at": event["created_at"],
        "questions": asked["questions"],
        "stage_name": payload.get("stage_name"),
        "answered": False,
        "dismissed": False,
        "answer": None,
        "answers": {},
        "raw_text": None,
    }
