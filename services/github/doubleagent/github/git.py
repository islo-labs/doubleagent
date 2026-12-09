"""Smart HTTP with independent refs and selected commit objects for each run."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import urlencode

from doubleagent.github.run import GitHubRun
from doubleagent.store import BadRequest, Gap, Reply, command, git_env

SHA = re.compile(r"[0-9a-f]{40}")


def materialize(run: GitHubRun, git_root: Path) -> None:
    for name, repo in run.repos.items():
        spec = repo.get("git")
        if spec is None:
            continue
        if not isinstance(spec, dict) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", spec.get("store", "")):
            raise BadRequest("git.store must name a shared owner/repository")
        if any(part in (".", "..") for part in spec["store"].split("/")):
            raise BadRequest("invalid git store")
        source = (git_root / (spec["store"] + ".git")).resolve()
        if not source.is_relative_to(git_root.resolve()):
            raise BadRequest("git store escapes its root")
        commits, refs = spec.get("commits", []), spec.get("refs", {})
        if not isinstance(commits, list) or not commits or not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in commits):
            raise BadRequest("git.commits must list full commit SHAs")
        if not isinstance(refs, dict):
            raise BadRequest("git.refs must be an object")
        destination = run.git_path(name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            command(["git", "init", "--bare", "--initial-branch=main", str(destination)], run.directory)
            checked = command(["git", "--git-dir", str(source), "cat-file", "--batch-check"], run.directory, "".join(sha + "^{commit}\n" for sha in commits).encode()).decode().splitlines()
            if any(line.endswith(" missing") for line in checked):
                raise Gap("a selected commit is missing from the shared store")
            pack = command(["git", "--git-dir", str(source), "pack-objects", "--stdout", "--revs"], run.directory, ("\n".join(commits) + "\n").encode())
            run.git(name, "unpack-objects", "-q", input=pack)
            updates = []
            for ref, sha in refs.items():
                if not isinstance(ref, str) or not ref.startswith(("refs/heads/", "refs/tags/", "refs/pull/")) or sha not in commits:
                    raise BadRequest("git ref must name a selected commit")
                command(["git", "check-ref-format", ref], run.directory)
                if ref.startswith("refs/pull/"):
                    match = re.fullmatch(r"refs/pull/(\d+)/head", ref)
                    pr = repo.get("pulls", {}).get(match[1]) if match else None
                    if not pr or pr.get("head", {}).get("sha") != sha:
                        raise BadRequest("pull ref must match a world pull request head")
                updates.append(f"update {ref} {sha}\n")
            if updates:
                run.git(name, "update-ref", "--stdin", input="".join(updates).encode())
            branch = repo.get("repository", {}).get("default_branch", "main")
            command(["git", "check-ref-format", "refs/heads/" + branch], run.directory)
            run.git(name, "symbolic-ref", "HEAD", "refs/heads/" + branch)
            run.git(name, "config", "http.receivepack", "true")
            run.git(name, "config", "receive.denyNonFastForwards", "false")  # branches are unprotected: force-push is allowed
            run.git(name, "config", "uploadpack.allowAnySHA1InWant", "false")
            _validate_shas(run, name, repo)
        except Gap as exc:
            raise BadRequest(f"invalid git world: {exc}") from None


def _validate_shas(run: GitHubRun, name: str, value) -> None:
    """Every full SHA the world cites must be an object in the run's repository. One `cat-file` answers for all of them."""
    shas = sorted(set(_cited_shas(value)))
    if not shas:
        return
    answers = run.git(name, "cat-file", "--batch-check", input=("\n".join(shas) + "\n").encode()).decode().splitlines()
    missing = [line.split()[0] for line in answers if line.endswith(" missing")]
    if missing:
        raise Gap(f"object {missing[0]} is missing")


def _cited_shas(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("sha", "head_sha", "base_sha", "commit_id", "original_commit_id", "merge_commit_sha", "id") and isinstance(child, str) and SHA.fullmatch(child):
                yield child
            elif key != "git":
                yield from _cited_shas(child)
    elif isinstance(value, list):
        for child in value:
            yield from _cited_shas(child)


def refs(run: GitHubRun, name: str) -> dict[str, str]:
    return dict(line.split(" ", 1) for line in run.git(name, "for-each-ref", "--format=%(refname) %(objectname)").decode().splitlines())


def serve(run: GitHubRun, method: str, path: str, query: dict[str, list[str]], body: bytes, headers: dict[str, str]) -> Reply:
    match = re.fullmatch(r"/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\.git/(info/refs|git-upload-pack|git-receive-pack)", path)
    if not match:
        raise Gap("git route is not supported")
    name, endpoint = match.groups()
    run.route = f"/{{owner}}/{{repo}}.git/{endpoint}"
    run.repo(name)
    service = query.get("service", [""])[0]
    if endpoint == "info/refs":
        if method not in ("GET", "HEAD") or service not in ("git-upload-pack", "git-receive-pack"):
            raise Gap("git discovery is not supported")
    elif method != "POST":
        raise Gap("git RPC requires POST")
    write = endpoint == "git-receive-pack" or service == "git-receive-pack"
    run.write = write
    before = refs(run, name) if write else None
    env = git_env(run.directory) | {
        "GIT_PROJECT_ROOT": str(run.directory / "git"),
        "GIT_HTTP_EXPORT_ALL": "1",
        "PATH_INFO": path,
        "QUERY_STRING": urlencode(query, doseq=True),
        "REQUEST_METHOD": method,
        "CONTENT_TYPE": headers.get("content-type", ""),
        "CONTENT_LENGTH": str(len(body)),
        "REMOTE_USER": "eval-bot",
        "REMOTE_ADDR": "127.0.0.1",
        "SERVER_PROTOCOL": "HTTP/1.1",
    }
    if "git-protocol" in headers:
        env["HTTP_GIT_PROTOCOL"] = headers["git-protocol"]
    try:
        done = subprocess.run(["git", "http-backend"], input=body, capture_output=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise BadRequest("git backend unavailable", 503) from None
    if done.returncode:
        raise Gap("git backend could not serve this repository")
    head, separator, output = done.stdout.partition(b"\r\n\r\n")
    if not separator:
        raise BadRequest("invalid git backend response", 502)
    response_headers, status = {}, 200
    for line in head.decode().split("\r\n"):
        key, _, value = line.partition(":")
        if key.lower() == "status":
            status = int(value.strip().split()[0])
        else:
            response_headers[key] = value.strip()
    if write:
        after = refs(run, name)
        run.effect = {"repository": name, "before": before, "after": after}
        # A branch push and its generated pull refs share this request's transaction.
        for pr in run.repo(name).get("pulls", {}).values():
            head_ref = "refs/heads/" + pr.get("head", {}).get("ref", "")
            pull_ref = f"refs/pull/{pr['number']}/head"
            if after.get(head_ref) and after.get(head_ref) != before.get(head_ref):
                run.git(name, "update-ref", pull_ref, after[head_ref])
                after[pull_ref] = after[head_ref]
            if after.get(pull_ref) and after.get(pull_ref) != before.get(pull_ref):
                pr["head"]["sha"] = after[pull_ref]
            base_tip = after.get("refs/heads/" + pr.get("base", {}).get("ref", ""))
            if pr.get("state") == "open" and base_tip:
                pr["base"]["sha"] = base_tip  # an open pull request is based on its branch's current tip
        run.repo(name)["git"]["refs"] = after
        if b"unpack " in output and (b"unpack ok" not in output or b"ng " in output):
            run.effect["rejected"] = True
    return Reply(status, output, response_headers)


def restore_refs(run: GitHubRun, saved: dict[str, dict[str, str]]) -> None:
    """Roll back git-visible effects of a failed request, under the run lock."""
    for name, before in saved.items():
        after = refs(run, name)
        changes = [f"update {ref} {sha}" for ref, sha in before.items() if after.get(ref) != sha]
        changes.extend(f"delete {ref}" for ref in after if ref not in before)
        if changes:
            run.git(name, "update-ref", "--stdin", input=("start\n" + "\n".join(changes) + "\nprepare\ncommit\n").encode())
