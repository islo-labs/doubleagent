"""Git data: refs, trees, blobs, git commits and annotated tags."""

from __future__ import annotations

import base64
from datetime import datetime

from doubleagent.github.rest.common import _effect, _identity, _list, _one, _required, _url
from doubleagent.github.rest.contents import _commit_object, _tree_after
from doubleagent.github.rest.pulls import sync_pull_refs
from doubleagent.github.rest.refs import _existing_ref, _full_ref, _git_ref, _ref_object, _tag_view
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


def _tree(run, full_name, ref, recursive):
    if not ref or ref.startswith("-"):
        raise Gap()
    sha = run.git(full_name, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{tree}}").decode().strip()
    args = ["ls-tree", "-z", "-l"] + (["-r"] if recursive else []) + [sha]
    entries = []
    for line in run.git(full_name, *args).split(b"\0"):
        if not line:
            continue
        info, path = line.split(b"\t", 1)
        mode, kind, obj, size = info.decode().split()
        item = {"path": path.decode(), "mode": mode, "type": kind, "sha": obj, "url": _url(run, full_name, f"/git/{'trees' if kind == 'tree' else 'blobs'}/{obj}")}
        if size.isdigit():
            item["size"] = int(size)
        entries.append(item)
    return {"sha": sha, "url": _url(run, full_name, f"/git/trees/{sha}"), "tree": entries, "truncated": False}


@repo_route("GET", "/git/trees/{ref:path}", needs_git=True)
def get_tree(ctx, ref):
    """A git tree (recursive when asked)."""
    return Reply(200, _tree(ctx.run, ctx.full_name, ref, _one(ctx.query, "recursive", "0") not in ("0", "false", False)))


@repo_route("GET", "/git/blobs/{sha:sha}", needs_git=True)
def get_blob(ctx, sha):
    """A git blob, base64 encoded."""
    data = ctx.run.git(ctx.full_name, "cat-file", "blob", sha)
    return Reply(200, {"sha": sha, "node_id": f"B_{sha}", "size": len(data), "url": _url(ctx.run, ctx.full_name, ctx.suffix), "encoding": "base64", "content": base64.b64encode(data).decode()})


@repo_route("GET", "/git/tags/{sha:sha}", needs_git=True)
def get_tag_object(ctx, sha):
    """An annotated tag object (tagger, message and the object it points at)."""
    return Reply(200, _tag_view(ctx.run, ctx.full_name, sha))


@repo_route("PATCH", "/git/refs/{ref:path}", needs_git=True)
def update_ref(ctx, ref):
    """Move a branch or tag to another commit; without force only a fast-forward is allowed."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "sha")
    full = _full_ref(ref)
    old = _existing_ref(run, full_name, full)
    if old is None:
        raise BadRequest("Reference does not exist")
    if full.startswith("refs/pull/"):
        raise BadRequest("Reference cannot be updated")
    try:
        sha = _git_ref(run, full_name, body["sha"])
    except Gap:
        raise BadRequest("Object does not exist") from None
    if not body.get("force"):
        try:
            run.git(full_name, "merge-base", "--is-ancestor", old, sha)
        except Gap:
            raise BadRequest("Update is not a fast forward", 422) from None
    run.git(full_name, "update-ref", full, sha, old)
    repo["git"].setdefault("refs", {})[full] = sha
    sync_pull_refs(run, full_name)
    _effect(run, "update_ref", {"ref": full, "sha": sha})
    return Reply(200, _ref_object(run, full_name, full, sha))


@repo_route("GET", "/git/ref/{ref:path}", needs_git=True, listing=False)
@repo_route("GET", "/git/refs/{ref:path}", needs_git=True, listing=True)
def get_ref(ctx, ref, listing):
    """One git reference such as heads/main or tags/v1; /git/refs/<prefix> lists the references under a prefix, as GitHub does."""
    full = _full_ref(ref)
    sha = _existing_ref(ctx.run, ctx.full_name, full)
    if sha is None:
        if listing:
            raw = ctx.run.git(ctx.full_name, "for-each-ref", "--format=%(refname)\t%(objectname)").decode()
            items = [_ref_object(ctx.run, ctx.full_name, name, found) for name, found in (line.split("\t") for line in raw.splitlines() if line) if name.startswith(full.rstrip("/") + "/")]
            if items:
                return _list(items, ctx.query, ctx.run.base_url, ctx.path)
        raise Gap()
    return Reply(200, _ref_object(ctx.run, ctx.full_name, full, sha))


@repo_route("GET", "/git/matching-refs/{ref:path}", needs_git=True)
def list_matching_refs(ctx, ref):
    """Git references whose name starts with the prefix."""
    prefix = _full_ref(ref)
    raw = ctx.run.git(ctx.full_name, "for-each-ref", "--format=%(refname)\t%(objectname)").decode()
    items = [_ref_object(ctx.run, ctx.full_name, name, sha) for name, sha in (line.split("\t") for line in raw.splitlines() if line) if name.startswith(prefix)]
    return _list(items, ctx.query, ctx.run.base_url, ctx.path)


@repo_route("POST", "/git/refs", needs_git=True)
def create_ref(ctx):
    """Create a branch or tag pointing at an existing commit."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "ref", "sha")
    ref = body["ref"]
    if not isinstance(ref, str) or not ref.startswith("refs/") or ref.startswith("refs/pull/"):
        raise BadRequest("Validation Failed: ref must start with refs/heads/ or refs/tags/")
    if _existing_ref(run, full_name, ref) is not None:
        raise BadRequest("Reference already exists")
    try:
        # A tag ref may point at an annotated tag object; branches always point at commits.
        sha = (
            run.git(full_name, "rev-parse", "--verify", "--end-of-options", body["sha"]).decode().strip()
            if ref.startswith("refs/tags/") and isinstance(body["sha"], str) and not body["sha"].startswith("-")
            else _git_ref(run, full_name, body["sha"])
        )
    except Gap:
        raise BadRequest("Object does not exist") from None
    run.git(full_name, "update-ref", ref, sha, "0" * 40)
    repo["git"].setdefault("refs", {})[ref] = sha
    _effect(run, "create_ref", {"ref": ref, "sha": sha})
    return Reply(201, _ref_object(run, full_name, ref, sha))


@repo_route("DELETE", "/git/refs/{ref:path}", needs_git=True)
def delete_ref(ctx, ref):
    """Delete a branch or tag (not the default branch, not pull request refs)."""
    run, repo, full_name = ctx.run, ctx.repo, ctx.full_name
    full = _full_ref(ref)
    sha = _existing_ref(run, full_name, full)
    if sha is None:
        raise BadRequest("Reference does not exist")
    if full.startswith("refs/pull/") or full == "refs/heads/" + ctx.metadata.get("default_branch", "main"):
        raise BadRequest("Reference cannot be deleted")
    run.git(full_name, "update-ref", "-d", full, sha)
    repo["git"].get("refs", {}).pop(full, None)
    _effect(run, "delete_ref", {"ref": full, "sha": sha})
    return Reply(204)


@repo_route("POST", "/git/blobs", needs_git=True)
def create_blob(ctx):
    """Create a blob from utf-8 or base64 content."""
    _required(ctx.body, "content")
    encoding = ctx.body.get("encoding", "utf-8")
    try:
        data = base64.b64decode(ctx.body["content"], validate=True) if encoding == "base64" else str(ctx.body["content"]).encode()
    except ValueError:
        raise BadRequest("Validation Failed: content is not valid Base64") from None
    sha = ctx.run.git(ctx.full_name, "hash-object", "-w", "--stdin", input=data).decode().strip()
    return Reply(201, {"sha": sha, "url": _url(ctx.run, ctx.full_name, f"/git/blobs/{sha}")})


@repo_route("POST", "/git/trees", needs_git=True)
def create_tree(ctx):
    """Create a tree from blob entries (path, mode, sha or content) on top of an optional base_tree."""
    run, full_name, body = ctx.run, ctx.full_name, ctx.body
    entries = body.get("tree")
    if not isinstance(entries, list) or not all(isinstance(item, dict) and item.get("path") for item in entries):
        raise BadRequest("Validation Failed: tree must be a list of entries with a path")
    edits = {}
    for item in entries:
        if item.get("type") == "tree":
            raise Gap("git/trees entries of type tree are not modelled; list the blobs with their full path")
        if "content" in item:
            blob = run.git(full_name, "hash-object", "-w", "--stdin", input=str(item["content"]).encode()).decode().strip()
        elif item.get("sha") is None:
            edits[item["path"]] = None
            continue
        else:
            blob = item["sha"]
            if run.git(full_name, "cat-file", "-t", blob).decode().strip() not in ("blob", "commit"):
                raise BadRequest("Validation Failed: tree.sha is not a blob")
        edits[item["path"]] = (item.get("mode", "100644"), blob)
    if body.get("base_tree"):
        try:
            run.git(full_name, "rev-parse", "--verify", "--end-of-options", body["base_tree"] + "^{tree}")
        except Gap:
            raise BadRequest("Validation Failed: base_tree does not exist") from None
    sha = _tree_after(run, full_name, body.get("base_tree"), edits)
    return Reply(201, _tree(run, full_name, sha, True))


@repo_route("POST", "/git/commits", needs_git=True)
def create_git_commit(ctx):
    """Create a commit object from a tree and parents (no ref moves)."""
    run, full_name, body = ctx.run, ctx.full_name, ctx.body
    _required(body, "message", "tree")
    args = []
    for parent in body.get("parents", []):
        try:
            args += ["-p", _git_ref(run, full_name, parent)]
        except Gap:
            raise BadRequest("Validation Failed: parent does not exist") from None
    try:
        run.git(full_name, "rev-parse", "--verify", "--end-of-options", body["tree"] + "^{tree}")
    except Gap:
        raise BadRequest("Validation Failed: tree does not exist") from None
    author, committer = body.get("author") or {}, body.get("committer") or body.get("author") or {}
    name, email = _identity(run)
    now = run.world["now"]
    env = {
        "GIT_AUTHOR_NAME": author.get("name", name),
        "GIT_AUTHOR_EMAIL": author.get("email", email),
        "GIT_AUTHOR_DATE": author.get("date", now),
        "GIT_COMMITTER_NAME": committer.get("name", name),
        "GIT_COMMITTER_EMAIL": committer.get("email", email),
        "GIT_COMMITTER_DATE": committer.get("date", now),
    }
    sha = run.git(full_name, "commit-tree", body["tree"], *args, "-m", body["message"], env=env).decode().strip()
    return Reply(201, _commit_object(run, full_name, sha))


@repo_route("POST", "/git/tags", needs_git=True)
def create_git_tag(ctx):
    """Create an annotated tag object (the tag ref is created separately with POST /git/refs)."""
    run, full_name, body = ctx.run, ctx.full_name, ctx.body
    _required(body, "tag", "message", "object", "type")
    try:
        target = run.git(full_name, "rev-parse", "--verify", "--end-of-options", body["object"]).decode().strip()
    except Gap:
        raise BadRequest("Validation Failed: object does not exist") from None
    tagger = body.get("tagger") or {}
    name, email = _identity(run)
    when = int(datetime.fromisoformat(str(tagger.get("date", run.world["now"])).replace("Z", "+00:00")).timestamp())
    text = (f"object {target}\ntype {body['type']}\ntag {body['tag']}\ntagger {tagger.get('name', name)} <{tagger.get('email', email)}> {when} +0000\n\n{body['message']}\n").encode()
    try:
        sha = run.git(full_name, "mktag", input=text).decode().strip()
    except Gap:
        raise BadRequest("Validation Failed: tag object is invalid") from None
    return Reply(201, _tag_view(run, full_name, sha))
