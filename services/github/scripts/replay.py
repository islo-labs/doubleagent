"""Replay GitHub API request logs against either side of the service migration.

Input worlds/logs and full replies may be private. Write them only to a private
local directory; the summary prints counts and hashes, never response content.
"""

import argparse
import base64
import hashlib
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def replay(url, world, rows, control_token, *, legacy=False, run_header="X-Doubleagent-Run-Token"):
    def request(method, path, body=None, *, control=False, token=None, headers=None):
        extra = dict(headers or {})
        if legacy:
            extra["Authorization"] = "Bearer " + (control_token if control else token)
        else:
            extra["X-Doubleagent-Control-Token" if control else run_header] = control_token if control else token
        if body is not None:
            extra["Content-Type"] = "application/json"
        req = Request(url.rstrip("/") + path, method=method, headers=extra, data=json.dumps(body).encode() if body is not None else None)
        try:
            response = urlopen(req, timeout=60)
        except HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            try:
                value = json.loads(data)
            except (ValueError, UnicodeError):
                value = {"base64": base64.b64encode(data).decode()}
            headers = {k.lower(): v for k, v in response.headers.items() if k.lower() in ("content-type", "x-github-request-id", "x-github-enterprise-version", "location", "link")}
            return {"status": response.status, "headers": headers, "body": value}

    seeded = request("POST", "/_doubleagent/seed", {"world": world} if legacy else world, control=True)
    if seeded["status"] != 201:
        raise RuntimeError(f"seed failed (HTTP {seeded['status']})")
    run = seeded["body"]
    try:
        replies = []
        for row in rows:
            if row.get("tool", "github") != "github":
                continue
            item = row.get("request", row)
            path = item["path"]
            if ".git/" in path:
                raise ValueError("API replay needs request bodies; hash-only git call rows cannot be replayed")
            query = urlencode(item.get("query", {}), doseq=True)
            if query:
                path += "?" + query
            replies.append(request(item["method"], path, item.get("body"), token=run["run_token"], headers=item.get("headers")))
        return replies
    finally:
        request("POST", "/_doubleagent/reset", {"run_id": run["run_id"]}, control=True)


def main():
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--world", type=Path, required=True)
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--legacy", action="store_true", help="eval server's old seed envelope and bearer credentials")
    parser.add_argument("--run-token-header", default="X-Doubleagent-Run-Token")
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.requests.read_text().splitlines() if line.strip()]
    replies = replay(args.url, json.loads(args.world.read_text()), rows, os.environ.get("DA_CONTROL_TOKEN", ""), legacy=args.legacy, run_header=args.run_token_header)
    encoded = json.dumps(replies, sort_keys=True, indent=2) + "\n"
    args.out.write_text(encoded)
    same = None
    if args.compare:
        same = replies == json.loads(args.compare.read_text())
    print(json.dumps({"replies": len(replies), "sha256": hashlib.sha256(encoded.encode()).hexdigest(), "same_replies": same}))
    if same is False:
        raise SystemExit("replay replies differ; inspect the private output files locally")


if __name__ == "__main__":
    main()
