"""web-api's error bodies: `{code, message, hint?, request_id}` and the status each code renders as."""

from __future__ import annotations

import uuid

from doubleagent_sdk import BadRequest

from islo.run import NAMESPACE

STATUS = {
    "AUTH_REQUIRED": 401,
    "ACCESS_DENIED": 403,
    "RESOURCE_NOT_FOUND": 404,
    "INVALID_INPUT": 400,
    "INVALID_REQUEST": 409,
    "VALIDATION_ERROR": 422,
    "INTERNAL_ERROR": 500,
    "SANDBOX_NOT_FOUND": 404,
}
MESSAGE = {
    "AUTH_REQUIRED": "Authentication required",
    "ACCESS_DENIED": "Access denied",
    "RESOURCE_NOT_FOUND": "Requested resource not found",
    "INVALID_INPUT": "Invalid input",
    "INVALID_REQUEST": "Request conflict",
    "VALIDATION_ERROR": "Invalid request parameters",
    "INTERNAL_ERROR": "An unexpected error occurred",
    "SANDBOX_NOT_FOUND": "Sandbox not found",
}


class IsloError(BadRequest):
    """A failure the real API reports with one of its codes. `message` defaults to the code's canonical one."""

    def __init__(self, code: str, message: str | None = None, hint: str | None = None):
        super().__init__(message or MESSAGE[code], STATUS[code])
        self.code, self.message, self.hint = code, message or MESSAGE[code], hint


def not_found() -> IsloError:
    return IsloError("RESOURCE_NOT_FOUND")


def conflict(message: str, hint: str) -> IsloError:
    return IsloError("INVALID_REQUEST", message, hint)


def invalid(field: str, problem: str = "Field required") -> IsloError:
    return IsloError("VALIDATION_ERROR", hint=f"{field}: {problem}")


HEX = set("0123456789abcdefABCDEF")
GROUPS = (8, 4, 4, 4, 12)


def uuid_problem(value: str) -> str | None:
    """Why the Rust `uuid` parser behind web-api rejects `value`, in its words; None when it parses.

    It takes the simple, hyphenated, braced and `urn:uuid:` forms.
    """
    text = value
    if text.startswith("urn:uuid:"):
        text = text[len("urn:uuid:") :]
    elif text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    if all(c in HEX for c in text) and len(text) == 32:
        return None
    parts = text.split("-")
    if [len(p) for p in parts] == list(GROUPS) and all(c in HEX for p in parts for c in p):
        return None
    for index, char in enumerate(value, 1):
        if char not in HEX and char != "-":
            return f"invalid character: expected an optional prefix of `urn:uuid:` followed by [0-9a-fA-F-], found `{char}` at {index}"
    if len(parts) == 1:
        return f"invalid length: expected length 32 for simple format, found {len(text)}"
    if len(parts) != 5:
        return f"invalid group count: expected 5, found {len(parts)}"
    group, size = next((i, len(p)) for i, p in enumerate(parts) if len(p) != GROUPS[i])
    return f"invalid group length in group {group}: expected {GROUPS[group]}, found {size}"


def bad_uuid(param: str, value: str) -> IsloError | None:
    """The 422 FastAPI answers a malformed UUID path parameter with, before any handler runs."""
    problem = uuid_problem(value)
    return IsloError("VALIDATION_ERROR", hint=f"path.{param}: Input should be a valid UUID, {problem}") if problem else None


def request_id(method: str, path: str, sent: str | None) -> str:
    """The client's `X-Request-Id` when it sent one, else an id derived from the method and path."""
    return sent or str(uuid.uuid5(NAMESPACE, f"request|{method}|{path}"))


def body(error: IsloError, method: str, path: str, sent: str | None) -> dict:
    """An error body carries the request id, which the response header carries too."""
    return {"code": error.code, "message": error.message, **({"hint": error.hint} if error.hint else {}), "request_id": request_id(method, path, sent)}
