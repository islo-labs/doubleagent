"""Commits, branches, tags, compare and archives."""

from __future__ import annotations

from doubleagent.github.rest.common import _html, _list, _one, _url
from doubleagent.github.rest.pulls import _files
from doubleagent.github.rest.refs import _git_commit, _git_ref, _refs
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import Gap, Reply


@repo_route("GET", "/commits/{ref:path}", needs_git=True, git_object=False)
@repo_route("GET", "/git/commits/{ref:path}", needs_git=True, git_object=True)
def get_commit(ctx, ref, git_object):
    """A commit with its files (/commits), or the bare git commit object (/git/commits)."""
    run, full_name = ctx.run, ctx.full_name
    commit = _git_commit(run, full_name, ref)
    accept = ctx.headers.get("accept", "")
    if not git_object and ("patch" in accept or "diff" in accept or accept.endswith(".sha")):
        text_type = {"Content-Type": "text/plain; charset=utf-8"}
        if accept.endswith(".sha"):
            return Reply(200, commit["sha"].encode(), text_type)
        if "patch" in accept:
            return Reply(200, run.git(full_name, "format-patch", "--stdout", "-1", commit["sha"]), text_type)
        parent = commit["parents"][0]["sha"] if commit["parents"] else "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
        return Reply(200, run.git(full_name, "diff", "-M", parent, commit["sha"]), text_type)
    if git_object:
        return Reply(
            200,
            {
                "sha": commit["sha"],
                "node_id": commit["node_id"],
                "url": commit["commit"]["url"],
                "html_url": commit["html_url"],
                "author": commit["commit"]["author"],
                "committer": commit["commit"]["committer"],
                "message": commit["commit"]["message"],
                "tree": commit["commit"]["tree"],
                "parents": commit["parents"],
                "verification": commit["commit"]["verification"],
            },
        )
    parent = commit["parents"][0]["sha"] if commit["parents"] else "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    files = _files(run, full_name, parent, commit["sha"])
    commit.update(files=files, stats={"additions": sum(f["additions"] for f in files), "deletions": sum(f["deletions"] for f in files), "total": sum(f["changes"] for f in files)})
    return Reply(200, commit)


@repo_route("GET", "/commits", needs_git=True)
def list_commits(ctx):
    """Commits reachable from sha (default branch), newest first, up to 1000."""
    run, full_name = ctx.run, ctx.full_name
    ref = _one(ctx.query, "sha", ctx.metadata.get("default_branch", "main"))
    sha = _git_ref(run, full_name, ref)
    options = ["--max-count=1000"]
    for key, flag in (("author", "--author="), ("committer", "--committer="), ("since", "--since="), ("until", "--until=")):
        if _one(ctx.query, key):
            options.append(flag + str(_one(ctx.query, key)))
    if any(_one(ctx.query, key) for key in ("author", "committer")):
        options += ["--regexp-ignore-case", "--fixed-strings"]
    path = ["--", str(_one(ctx.query, "path"))] if _one(ctx.query, "path") else []
    shas = run.git(full_name, "rev-list", *options, sha, *path).decode().split()
    return _list([_git_commit(run, full_name, sha) for sha in shas], ctx.query, run.base_url, ctx.path)


@repo_route("GET", "/branches", needs_git=True)
def list_branches(ctx):
    """Branches (refs/heads) with their head commit."""
    items = [{"name": name, "commit": {"sha": sha, "url": _url(ctx.run, ctx.full_name, f"/commits/{sha}")}, "protected": False} for name, sha in _refs(ctx.run, ctx.full_name, "refs/heads")]
    return _list(items, ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/branches/{branch:path}", needs_git=True)
def get_branch(ctx, branch):
    """One branch with its head commit."""
    if branch not in dict(_refs(ctx.run, ctx.full_name, "refs/heads")):
        raise Gap()
    commit = _git_commit(ctx.run, ctx.full_name, "refs/heads/" + branch)
    return Reply(
        200, {"name": branch, "commit": commit, "protected": False, "_links": {"self": _url(ctx.run, ctx.full_name, f"/branches/{branch}"), "html": _html(ctx.run, ctx.full_name, f"/tree/{branch}")}}
    )


@repo_route("GET", "/tags", needs_git=True)
def list_tags(ctx):
    """Tags (refs/tags) with their commit."""
    items = []
    for name, sha in _refs(ctx.run, ctx.full_name, "refs/tags"):
        peeled = _git_ref(ctx.run, ctx.full_name, sha)  # an annotated tag lists the commit it points at
        items.append(
            {
                "name": name,
                "zipball_url": _url(ctx.run, ctx.full_name, f"/zipball/refs/tags/{name}"),
                "tarball_url": _url(ctx.run, ctx.full_name, f"/tarball/refs/tags/{name}"),
                "node_id": f"TAG_{sha[:12]}",
                "commit": {"sha": peeled, "url": _url(ctx.run, ctx.full_name, f"/commits/{peeled}")},
            }
        )
    return _list(items, ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/tarball/{ref:path}", needs_git=True, fmt="tar.gz", media="application/x-gzip")
@repo_route("GET", "/zipball/{ref:path}", needs_git=True, fmt="zip", media="application/zip")
def get_archive(ctx, ref, fmt, media):
    """A source archive of a branch, tag or commit."""
    run, full_name = ctx.run, ctx.full_name
    sha = _git_ref(run, full_name, ref)
    name = f"{full_name.split('/')[1]}-{ref.replace('/', '-')}"
    data = run.git(full_name, "archive", f"--format={fmt}", f"--prefix={name}/", sha)
    return Reply(200, data, {"Content-Type": media, "Content-Disposition": f"attachment; filename={name}.{'zip' if fmt == 'zip' else 'tar.gz'}"})


@repo_route("GET", "/compare/{base:path}...{head:path}", needs_git=True)
def compare_commits(ctx, base, head):
    """Compare two refs: ahead and behind counts, commits and files from the merge base."""
    run, full_name, suffix = ctx.run, ctx.full_name, ctx.suffix
    base = _git_ref(run, full_name, base)
    head = _git_ref(run, full_name, head)
    merge = run.git(full_name, "merge-base", base, head).decode().strip()
    ahead = run.git(full_name, "rev-list", f"{base}..{head}").decode().split()
    behind = run.git(full_name, "rev-list", f"{head}..{base}").decode().split()
    status = "identical" if base == head else "diverged" if ahead and behind else "ahead" if ahead else "behind"
    accept = ctx.headers.get("accept", "")
    if "patch" in accept or "diff" in accept:
        text_type = {"Content-Type": "text/plain; charset=utf-8"}
        if "patch" in accept:
            return Reply(200, run.git(full_name, "format-patch", "--stdout", f"{merge}..{head}"), text_type)
        return Reply(200, run.git(full_name, "diff", "-M", f"{merge}", head), text_type)
    return Reply(
        200,
        {
            "url": _url(run, full_name, suffix),
            "html_url": _html(run, full_name, suffix),
            "permalink_url": _html(run, full_name, suffix),
            "diff_url": _html(run, full_name, suffix + ".diff"),
            "patch_url": _html(run, full_name, suffix + ".patch"),
            "status": status,
            "ahead_by": len(ahead),
            "behind_by": len(behind),
            "total_commits": len(ahead),
            "base_commit": _git_commit(run, full_name, base),
            "merge_base_commit": _git_commit(run, full_name, merge),
            "commits": [_git_commit(run, full_name, sha) for sha in reversed(ahead)],
            "files": _files(run, full_name, merge, head),
        },
    )
