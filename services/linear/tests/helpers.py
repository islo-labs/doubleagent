import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def raw(url, path, token="", body=None, method=None, headers=None):
    auth = "X-Doubleagent-Control-Token" if path.startswith("/_doubleagent/") else "X-Doubleagent-Run-Token"
    request = Request(
        url + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={auth: token, "Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.load(response), response.headers
    except HTTPError as exc:
        return exc.code, json.load(exc), exc.headers


def seed(http, world):
    status, seeded, _ = raw(http, "/_doubleagent/seed", "control", world)
    assert status == 201, seeded
    return seeded
