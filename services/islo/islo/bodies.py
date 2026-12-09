"""The JSON bodies of the line-run controls, validated as web-api's pydantic models do (`src/lines/schemas/manifests.py`), before the run is looked up.

A field is `(check, required)`. A name no field claims is "Extra inputs are not permitted", as every model here has `extra="forbid"`. The hint joins
the problems as `loc: message; ...`, in pydantic's words, as the questions body does.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from islo import questions
from islo.errors import IsloError

Check = Callable[[Any, str, questions.Problems], Any]
Field = tuple[Check, bool]


def nullable(check: Check) -> Check:
    def run(value: Any, loc: str, problems: questions.Problems) -> Any:
        return None if value is None else check(value, loc, problems)

    return run


def mapping(value: Any, loc: str, problems: questions.Problems) -> dict | None:
    if not isinstance(value, dict):
        problems.append((loc, "Input should be a valid dictionary"))
        return None
    return value


text = questions.string
flag = questions.boolean

STOP: dict[str, Field] = {"reason": (nullable(text), False), "skip_current_stage": (flag, False)}
STEER: dict[str, Field] = {
    "stage_name": (text, True),
    "params": (mapping, False),
    "reason": (nullable(text), False),
    "reset_iterations": (flag, False),
    "reset_usage": (flag, False),
    "fresh_session": (flag, False),
}
RETRY: dict[str, Field] = {"reset_iterations": (flag, False), "reset_usage": (flag, False)}
ASK: dict[str, Field] = {"message": (partial(text, minimum=1, maximum=10000), True), "origin": (nullable(text), False)}


def validate(body: dict, fields: dict[str, Field]) -> dict:
    """`body` with every field checked and converted (a lax boolean becomes a bool). Raises the 422 web-api sends."""
    problems: questions.Problems = []
    found: dict[str, Any] = {}
    for name, (check, required) in fields.items():
        if name in body:
            found[name] = check(body[name], name, problems)
        elif required:
            questions.missing(name, problems)
    problems += [(name, "Extra inputs are not permitted") for name in body if name not in fields]
    if problems:
        raise IsloError("VALIDATION_ERROR", hint="; ".join(f"{loc}: {message}" for loc, message in problems))
    return {**body, **found}
