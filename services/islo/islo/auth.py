"""The access-key exchange: `POST /auth/token` trades the run token for a session JWT, which later calls carry as the bearer.

The JWT authenticates the CLI inside the run selected by the gateway header.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import timedelta

from doubleagent_sdk import Reply, Request

from islo.router import route
from islo.run import IsloRun

TENANT = {"id": "acme-evals", "name": "acme-evals", "plan": "team"}
ISSUER = "doubleagent"
SERVICE = "islo"


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def segment(value: dict) -> str:
    return b64(json.dumps(value, separators=(",", ":")).encode())


def signature(run_token: str, signing_input: str) -> str:
    return b64(hmac.new(run_token.encode(), signing_input.encode(), hashlib.sha256).digest())


def session_token(state: IsloRun) -> str:
    """The JWT `POST /auth/token` returns. It carries the run token (how a later bearer finds its run) and an `exp` the CLI caches by.

    The CLI reads `exp` with a base64 engine that rejects padding, after padding the payload itself, so a payload whose
    encoding needs padding is never cached and every command exchanges the key again. `pad` makes the payload a multiple of 3 bytes.
    """
    issued = state.instant()
    claims = {
        "iss": ISSUER,
        "svc": SERVICE,
        "sub": state.uid("user"),
        "dct": TENANT["id"],
        "tenant_id": TENANT["id"],
        "tenant_name": TENANT["name"],
        "iat": int(issued.timestamp()),
        "exp": int((issued + timedelta(days=3650)).timestamp()),
        "run": state.token,
    }
    pad = 0
    while len(json.dumps({**claims, "pad": "x" * pad}, separators=(",", ":")).encode()) % 3:
        pad += 1
    signing_input = f"{segment({'alg': 'HS256', 'typ': 'JWT'})}.{segment({**claims, 'pad': 'x' * pad})}"
    return f"{signing_input}.{signature(state.token, signing_input)}"


def session_run_token(bearer: str) -> str | None:
    """The run token inside a session JWT this service signed, else None (not a JWT, a foreign one, or one with a wrong signature)."""
    parts = bearer.split(".")
    if len(parts) != 3:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(claims, dict) or claims.get("iss") != ISSUER or claims.get("svc") != SERVICE or not isinstance(claims.get("run"), str):
        return None
    expected = signature(claims["run"], f"{parts[0]}.{parts[1]}")
    return claims["run"] if hmac.compare_digest(parts[2].encode(), expected.encode()) else None


def run_token(bearer: str) -> str:
    """The run token inside a session JWT this service issued, else the bearer itself."""
    return session_run_token(bearer) or bearer


@route("POST", "/auth/token")
def exchange_access_key(state: IsloRun, request: Request, args: dict) -> Reply:
    """Exchange the run token for a session JWT. Accepted only when the run token is the access key."""
    return Reply(200, {"session_token": session_token(state)})
