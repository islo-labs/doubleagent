"""Repository contents: reads, and file writes that commit through the API."""

from __future__ import annotations

import base64
from urllib.parse import quote

from doubleagent.github.rest.common import (
    _commit_env,
    _effect,
    _html,
    _identity,
    _one,
    _required,
    _url,
    public,
)
from doubleagent.github.rest.pulls import sync_pull_refs
from doubleagent.github.rest.refs import _existing_ref, _git_commit, _git_ref
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


def read_contents(run, repo, full_name, path, query, headers):
    """Read the same synthetic file or directory for REST and raw-file transport."""
    ref = _one(query, "ref", repo.get("repository", {}).get("default_branch", "main"))
    seeded = repo.get("contents", {}).get(path)
    raw = "raw" in headers.get("accept", "") or _one(query, "raw") == "1"
    if seeded is not None and not repo.get("git") and ref == repo.get("repository", {}).get("default_branch", "main"):
        if raw:
            if "$blob" in seeded:
                return Reply(200, run.blob(seeded), {"Content-Type": "application/octet-stream"})
            if seeded.get("encoding") == "base64":
                return Reply(200, base64.b64decode(seeded.get("content", "")), {"Content-Type": "application/octet-stream"})
        return Reply(200, public(seeded))
    sha = _git_ref(run, full_name, ref)
    listing = run.git(full_name, "ls-tree", "-z", sha, "--", path).split(b"\0") if path else []
    if path and (not listing or not listing[0]):
        raise Gap()
    is_dir = not path or listing[0].split(b" ", 2)[1] == b"tree"
    if is_dir:
        tree_ref = f"{sha}:{path}" if path else sha
        entries = run.git(full_name, "ls-tree", "-z", "-l", tree_ref).split(b"\0")
        results = []
        for entry in entries:
            if not entry:
                continue
            info, name = entry.split(b"\t", 1)
            mode, kind, obj, size = info.decode().split()
            item_path = f"{path}/{name.decode()}".lstrip("/")
            item = _content_metadata(run, full_name, item_path, obj, kind == "tree", sha)
            item["size"] = int(size) if size.isdigit() else 0
            results.append(item)
        return Reply(200, results)
    obj = listing[0].split(b"\t", 1)[0].split()[2].decode()
    data = run.git(full_name, "cat-file", "blob", obj)
    if raw:
        return Reply(200, data, {"Content-Type": "application/octet-stream"})
    result = _content_metadata(run, full_name, path, obj, False, sha)
    result.update(size=len(data), encoding="base64", content=base64.b64encode(data).decode() + "\n")
    return Reply(200, result)


def _content_metadata(run, full_name, path, sha, is_dir, ref):
    url = _url(run, full_name, f"/contents/{quote(path)}?ref={ref}")
    html = _html(run, full_name, f"/{'tree' if is_dir else 'blob'}/{ref}/{quote(path)}")
    git_url = _url(run, full_name, f"/git/{'trees' if is_dir else 'blobs'}/{sha}")
    return {
        "name": path.rsplit("/", 1)[-1],
        "path": path,
        "sha": sha,
        "size": 0,
        "url": url,
        "html_url": html,
        "git_url": git_url,
        "download_url": None if is_dir else (f"https://raw.githubusercontent.com/{full_name}/{ref}/{quote(path)}" if run.routed else url + "&raw=1"),
        "type": "dir" if is_dir else "file",
        "_links": {"self": url, "git": git_url, "html": html},
    }


@repo_route("GET", "/contents")
@repo_route("GET", "/contents/{file_path:path}")
def get_contents(ctx, file_path=""):
    """A file or directory: seeded in a sparse world, read from git otherwise."""
    return read_contents(ctx.run, ctx.repo, ctx.full_name, file_path.lstrip("/"), ctx.query, ctx.headers)


@repo_route("GET", "/readme")
def get_readme(ctx):
    """The repository README."""
    repo = ctx.repo
    readme = next((name for name in repo.get("contents", {}) if name.lower() in ("readme.md", "readme.rst", "readme")), "README.md")
    return read_contents(ctx.run, repo, ctx.full_name, readme, ctx.query, ctx.headers)


def _tree_after(run, full_name, parent, edits):
    """The tree of a commit with files written (path -> (mode, blob sha)) or removed (path -> None)."""
    import tempfile

    with tempfile.TemporaryDirectory(dir=run.directory) as scratch:
        env = {"GIT_INDEX_FILE": scratch + "/index", "GIT_WORK_TREE": scratch}
        if parent:
            run.git(full_name, "read-tree", parent, env=env)
        for path, entry in edits.items():
            if entry is None:
                run.git(full_name, "update-index", "--force-remove", "--", path, env=env)
            else:
                run.git(full_name, "update-index", "--add", "--cacheinfo", f"{entry[0]},{entry[1]},{path}", env=env)
        return run.git(full_name, "write-tree", env=env).decode().strip()


def _contents_commit(ctx, file_path, content):
    """Commit one file change (content None deletes) on a branch and return the new commit and file entry."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "message")
    if not file_path or file_path.startswith("/") or ".." in file_path.split("/"):
        raise BadRequest("Validation Failed: invalid path")
    branch = body.get("branch") or ctx.metadata.get("default_branch", "main")
    ref = "refs/heads/" + branch
    parent = _existing_ref(run, full_name, ref)
    if parent is None:
        raise Gap(f"branch {branch} not found")
    current = run.git(full_name, "ls-tree", "-z", parent, "--", file_path).split(b"\0")[0]
    existing = current.split(b"\t", 1)[0].split()[2].decode() if current else None
    if existing and body.get("sha") != existing:
        raise BadRequest(f"{file_path} does not match {existing}" if body.get("sha") else 'Invalid request.\n\n"sha" wasn\'t supplied.', 409 if body.get("sha") else 422)
    if content is None and not existing:
        raise Gap()
    if content is not None and not existing and body.get("sha"):
        raise BadRequest("Validation Failed: sha does not match any file", 422)
    entry = None
    if content is not None:
        blob = run.git(full_name, "hash-object", "-w", "--stdin", input=content).decode().strip()
        entry = ("100644", blob)
    tree = _tree_after(run, full_name, parent, {file_path: entry})
    name, email = _identity(run)
    who = body.get("committer") or {}
    env = _commit_env(run, (who.get("name", name), who.get("email", email), who.get("date", run.world["now"])))
    sha = run.git(full_name, "commit-tree", tree, "-p", parent, "-m", body["message"], env=env).decode().strip()
    run.git(full_name, "update-ref", ref, sha, parent)
    repo["git"].setdefault("refs", {})[ref] = sha
    sync_pull_refs(run, full_name)
    return sha, entry


def _commit_object(run, full_name, sha):
    commit = _git_commit(run, full_name, sha)
    return {
        "sha": sha,
        "node_id": commit["node_id"],
        "url": commit["commit"]["url"],
        "html_url": commit["html_url"],
        "author": commit["commit"]["author"],
        "committer": commit["commit"]["committer"],
        "message": commit["commit"]["message"],
        "tree": commit["commit"]["tree"],
        "parents": commit["parents"],
        "verification": commit["commit"]["verification"],
    }


@repo_route("PUT", "/contents/{file_path:path}", needs_git=True)
def put_contents(ctx, file_path):
    """Create or update a file on a branch with one commit (sha of the current blob is required to update)."""
    try:
        content = base64.b64decode(ctx.body.get("content", ""), validate=True)
    except ValueError:
        raise BadRequest("Validation Failed: content is not valid Base64") from None
    if "content" not in ctx.body:
        raise BadRequest('Invalid request.\n\n"content" wasn\'t supplied.')
    created = (
        ctx.run.git(
            ctx.full_name,
            "ls-tree",
            "--name-only",
            _existing_ref(ctx.run, ctx.full_name, "refs/heads/" + (ctx.body.get("branch") or ctx.metadata.get("default_branch", "main"))) or "HEAD",
            "--",
            file_path,
        ).strip()
        == b""
    )
    sha, entry = _contents_commit(ctx, file_path, content)
    shown = _content_metadata(ctx.run, ctx.full_name, file_path, entry[1], False, ctx.body.get("branch") or ctx.metadata.get("default_branch", "main"))
    shown["size"] = len(content)
    _effect(ctx.run, "put_contents", {"path": file_path, "commit": sha})
    return Reply(201 if created else 200, {"content": shown, "commit": _commit_object(ctx.run, ctx.full_name, sha)})


@repo_route("DELETE", "/contents/{file_path:path}", needs_git=True)
def delete_contents(ctx, file_path):
    """Delete a file from a branch with one commit."""
    sha, _ = _contents_commit(ctx, file_path, None)
    _effect(ctx.run, "delete_contents", {"path": file_path, "commit": sha})
    return Reply(200, {"content": None, "commit": _commit_object(ctx.run, ctx.full_name, sha)})
