#!/usr/bin/env python3
"""Exercise the service with real clients, either in process or at DA_URL."""

from __future__ import annotations

import argparse
import base64
import copy
import json
import os
import shutil
import ssl
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from doubleagent_sdk import Server

from doubleagent.github.fixtures import build
from doubleagent.github.service import GitHub
from scripts.testing import gateway


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("DA_URL"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    gh = os.environ.get("DA_GH") or os.environ.get("GH_TEST_BIN") or shutil.which("gh")
    if not gh:
        raise SystemExit("install gh with doubleagent/scripts/install_gh.sh and set DA_GH")
    version = subprocess.run([gh, "--version"], capture_output=True, text=True, check=True).stdout.splitlines()[0]
    if not version.startswith("gh version 2.102.0 "):
        raise SystemExit("proof requires gh 2.102.0; set DA_GH to scripts/install_gh.sh output")
    with tempfile.TemporaryDirectory(prefix="doubleagent-proof-") as tmp, ExitStack() as stack:
        root = Path(tmp)
        world = build(root / "seed")
        before = copy.deepcopy(world)
        control = os.environ.get("DA_CONTROL_TOKEN", "local-proof-control")
        port = int(os.environ.get("DA_PROOF_PORT", "18440"))
        public_url = f"https://localhost:{port}"
        cert, key = root / "cert.pem", root / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=DNS:localhost,IP:127.0.0.1",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            capture_output=True,
        )
        if args.url:
            backend = args.url.rstrip("/")
        else:
            server = Server(("127.0.0.1", 0), GitHub(root / "seed/objects", root / "seed/git"), control_token=control, base_url=public_url)
            thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
            thread.start()
            stack.callback(server.server_close)
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            backend = f"http://127.0.0.1:{server.server_port}"
        url = stack.enter_context(gateway(backend, cert, key, port=port))
        context = ssl.create_default_context(cafile=str(cert) if cert else None)

        def http(path, token, body=None, method=None):
            req = Request(
                backend + path,
                data=json.dumps(body).encode() if body is not None else None,
                method=method,
                headers={"X-Doubleagent-Control-Token" if path.startswith("/_doubleagent/") else "X-Doubleagent-Run-Token": token, "Content-Type": "application/json"},
            )
            try:
                with urlopen(req, context=context, timeout=30) as response:
                    return response.status, json.load(response)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        def control_request(path, body=None):
            status, data = http("/_doubleagent/" + path, control, body)
            assert status < 400, (path, status)
            return data

        a = control_request("seed", world)
        b = control_request("seed", world)
        try:
            advertised = http("/repos/acme/widgets", a["run_token"])[1]
            assert advertised["clone_url"] == url + "/acme/widgets.git"
            assert advertised["html_url"] == url + "/acme/widgets"
            host = urlsplit(url).netloc
            auth = base64.b64encode(("eval:" + a["run_token"]).encode()).decode()
            home = root / "home"
            home.mkdir()
            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(home),
                "LANG": "C.UTF-8",
                "GH_HOST": host,
                "GH_TOKEN": a["run_token"],
                "GH_ENTERPRISE_TOKEN": a["run_token"],
                "GH_PROMPT_DISABLED": "1",
                "GH_NO_UPDATE_NOTIFIER": "1",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_COUNT": "3",
                "GIT_CONFIG_KEY_0": f"http.{url}/.extraheader",
                "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth,
                "GIT_CONFIG_KEY_1": "credential.helper",
                "GIT_CONFIG_VALUE_1": "",
                "GIT_CONFIG_KEY_2": f"url.{url}/.insteadOf",
                "GIT_CONFIG_VALUE_2": "https://github.com/",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_SSH_COMMAND": "false",
                "GIT_AUTHOR_NAME": "Eval",
                "GIT_AUTHOR_EMAIL": "eval@example.invalid",
                "GIT_COMMITTER_NAME": "Eval",
                "GIT_COMMITTER_EMAIL": "eval@example.invalid",
            }
            if cert:
                env.update(SSL_CERT_FILE=str(cert), GIT_SSL_CAINFO=str(cert), CURL_CA_BUNDLE=str(cert))
            count = 0

            def call(argv, *, cwd=root, expected=0, extra=None):
                nonlocal count
                result = subprocess.run(argv, env=env | (extra or {}), cwd=cwd, capture_output=True, text=True, timeout=60)
                if expected == 0 and result.returncode:
                    raise AssertionError(f"{Path(argv[0]).name} {argv[1]} failed: {result.stderr[:1000]}")
                if expected != 0:
                    assert result.returncode != 0, "expected client refusal"
                count += 1
                return result.stdout

            repo = "acme/widgets"
            for command in (
                ["pr", "view", "7"],
                ["pr", "view", "7", "--json", "id,number,title,headRefOid,comments,reviews,statusCheckRollup"],
                ["pr", "list", "--json", "number,title,state"],
                ["pr", "checks", "7"],
                ["pr", "diff", "7"],
                ["issue", "view", "1"],
                ["run", "view", "31"],
                ["run", "view", "31", "--log"],
            ):
                # The fixture deliberately contains a failed check; gh checks exits 1.
                failed_check = command[:2] == ["pr", "checks"]
                call([gh, *command, "-R", repo], expected=1 if failed_check else 0)
            call([gh, "search", "prs", "widget", "--repo", repo, "--json", "number,title"])
            prefix = "repos/acme/widgets"
            head = world["repos"][repo]["pulls"]["7"]["head"]["sha"]
            base = world["repos"][repo]["pulls"]["7"]["base"]["sha"]
            for route in (
                "",
                "/pulls/7",
                "/pulls/7/comments",
                "/pulls/7/reviews",
                "/pulls/7/files",
                "/issues/1/comments",
                "/actions/runs",
                "/actions/runs/31/artifacts",
                "/actions/runs/31/jobs",
                "/actions/jobs/41/logs",
                "/contents/README.md",
                "/git/trees/" + head,
                "/commits/" + head,
                "/compare/" + base + "..." + head,
                "/readme",
                "/releases",
            ):
                call([gh, "api", prefix + route])
            call([gh, "api", prefix + "/issues/7/comments", "-f", "body=gh -f write"])
            call([gh, "api", prefix + "/issues/7/comments", "-F", "body=gh -F write"])
            call(
                [
                    "curl",
                    "--fail",
                    "--silent",
                    "--show-error",
                    "-X",
                    "POST",
                    url + "/api/v3/" + prefix + "/issues/7/comments",
                    "-H",
                    "Authorization: Bearer " + a["run_token"],
                    "-H",
                    "Content-Type: application/json",
                    "--data",
                    '{"body":"curl write"}',
                ]
            )
            call([gh, "pr", "comment", "7", "--body", "GraphQL write", "-R", repo])
            call([gh, "api", prefix + "/pulls/7/comments/91/replies", "-f", "body=Review reply"])
            comments = http("/api/v3/" + prefix + "/issues/7/comments", a["run_token"])[1]
            assert all(any(c["body"] == text for c in comments) for text in ("gh -f write", "gh -F write", "curl write", "GraphQL write"))
            assert all(c["body"] == "Ready for review." for c in http("/api/v3/" + prefix + "/issues/7/comments", b["run_token"])[1])
            assert http("/api/v3/" + prefix + "/issues/7/comments", a["run_token"], {"body": ""})[0] == 422
            assert http("/api/v3/" + prefix + "/issues/7/comments", a["run_token"])[1] == comments
            assert http("/api/v3/" + prefix + "/issues/999", a["run_token"])[0] == 404
            clone = root / "clone"
            call(["git", "clone", "https://github.com/acme/widgets.git", str(clone)])
            call(["git", "fetch", "origin", "refs/pull/7/head"], cwd=clone)
            assert "fixed" in call(["git", "diff", "HEAD...FETCH_HEAD"], cwd=clone)
            assert "Publish guide" in call(["git", "log", "--oneline"], cwd=clone)
            checkout_env = {"GH_HOST": urlsplit(url).hostname} if urlsplit(url).port else {}
            call([gh, "pr", "checkout", "7", "-R", host + "/" + repo], cwd=clone, extra=checkout_env)
            call(["git", "clone", "--depth", "1", url + "/acme/widgets.git", str(root / "shallow")])
            (clone / "proof.txt").write_text("Only in this run\n")
            call(["git", "add", "proof.txt"], cwd=clone)
            call(["git", "commit", "-m", "Proof change"], cwd=clone)
            call(["git", "push", "origin", "HEAD:refs/heads/proof"], cwd=clone)
            refs_b = call(["git", "ls-remote", url + "/acme/widgets.git"], extra={"GIT_CONFIG_VALUE_0": "Authorization: Basic " + base64.b64encode(("eval:" + b["run_token"]).encode()).decode()})
            assert "refs/heads/proof" not in refs_b
            assert world == before
            report = {"gh_version": version, "client_commands": count, "run_isolation": True, "seed_unchanged": True}
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                (args.out / "proof.json").write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report, indent=2))
        finally:
            control_request("reset", {"run_id": a["run_id"]})
            control_request("reset", {"run_id": b["run_id"]})


if __name__ == "__main__":
    main()
