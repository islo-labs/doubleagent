"""The Islo route table: `@route(method, template)` registers a handler, `match` finds one for a request."""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs

from doubleagent_sdk import BadRequest, Request, Router
from doubleagent_sdk.core import json_body as sdk_json_body

from islo.errors import IsloError
from islo.run import IsloRun

ROUTER = Router()
ROUTES = ROUTER.routes
route = ROUTER.route
match = ROUTER.match


def json_body(data: bytes, content_type: str = "") -> dict:
    if content_type.split(";", 1)[0] == "application/x-www-form-urlencoded":
        return {key: values[-1] for key, values in parse_qs(data.decode(), keep_blank_values=True).items()}
    return sdk_json_body(data)


def payload(state: IsloRun, request: Request) -> dict:
    """The JSON body of a write, kept in the call record. A body that is not an object is FastAPI's 422, not the core's 400."""
    try:
        state.body = json_body(request.body, request.headers.get("content-type", ""))
    except BadRequest as exc:
        if str(exc) != "body must be an object":
            raise
        raise IsloError("VALIDATION_ERROR", hint="Input should be a valid dictionary or object to extract fields from") from None
    return state.body


def number(query: dict[str, list[str]], name: str, default: int) -> int:
    try:
        return max(int(query.get(name, [default])[0]), 0)
    except ValueError:
        raise IsloError("INVALID_INPUT", hint=f"{name} must be an integer") from None


def limit(query: dict[str, list[str]], default: int, high: int) -> int:
    """The `limit` query parameter, which FastAPI bounds to 1..`high` and answers with a 422 when it is not."""
    raw = query.get("limit", [None])[0]
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise IsloError("VALIDATION_ERROR", hint="query.limit: Input should be a valid integer, unable to parse string as an integer") from None
    if value < 1:
        raise IsloError("VALIDATION_ERROR", hint="query.limit: Input should be greater than or equal to 1")
    if value > high:
        raise IsloError("VALIDATION_ERROR", hint=f"query.limit: Input should be less than or equal to {high}")
    return value


def encode_cursor(**fields: int | str) -> str:
    return base64.urlsafe_b64encode(json.dumps(fields).encode()).decode().rstrip("=")


def decode_cursor(cursor: str, key: str, **bound: str) -> int:
    """The position a cursor holds. `bound` fields (a sort) must be the ones it was issued with, else it is web-api's 400 "Invalid cursor"."""
    try:
        fields = json.loads(base64.urlsafe_b64decode(cursor + "=="))
        if any(fields.get(name) != value for name, value in bound.items()):
            raise ValueError
        return int(fields[key])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise IsloError("INVALID_INPUT", hint="Invalid cursor") from None
