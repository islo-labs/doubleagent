"""Pull requests: list, create, update, files, commits, mergeability, merge and update-branch."""

from __future__ import annotations

import re
from urllib.parse import quote

from doubleagent.github.rest.common import (
    _actor,
    _belongs,
    _change_people,
    _commit_env,
    _effect,
    _html,
    _list,
    _new,
    _newest_first,
    _one,
    _pull,
    _required,
    _url,
    public,
)
from doubleagent.github.rest.refs import _branch_sha, _git_commit, _git_ref
from doubleagent.github.rest.registry import repo_route, serve
from doubleagent.store import BadRequest, Gap, Reply


def _diff(run, full_name, pull):
    if "diff" in pull and not run.repo(full_name).get("git"):
        return run.blob(pull["diff"])
    return run.git(full_name, "diff", f"{pull['base']['sha']}...{pull['head']['sha']}")


def _files(run, full_name, base, head):
    files = []
    # -z numstat prints a rename as "adds<TAB>dels<TAB>" followed by the old and new path as separate NUL fields.
    parts = run.git(full_name, "diff", "-M", "--numstat", "-z", base, head, "--").split(b"\0")
    index = 0
    while index < len(parts):
        entry = parts[index].decode()
        index += 1
        if not entry:
            continue
        additions, deletions, filename = entry.split("\t", 2)
        previous = None
        if filename == "":
            previous, filename = parts[index].decode(), parts[index + 1].decode()
            index += 2
        name = filename
        status = "renamed" if previous else "modified"
        if previous:
            pass
        elif run.git(full_name, "ls-tree", "--name-only", base, "--", name).strip() == b"":
            status = "added"
        elif run.git(full_name, "ls-tree", "--name-only", head, "--", name).strip() == b"":
            status = "removed"
        add = int(additions) if additions.isdigit() else 0
        delete = int(deletions) if deletions.isdigit() else 0
        revision = base if status == "removed" else head
        blob = run.git(full_name, "ls-tree", "-z", revision, "--", name).split(b"\t", 1)[0].split()[2].decode()
        patch = run.git(full_name, "diff", "-M", base, head, "--", *([previous] if previous else []), name).decode()
        entry = {
            "sha": blob,
            "filename": filename,
            "status": status,
            "additions": add,
            "deletions": delete,
            "changes": add + delete,
            "blob_url": _html(run, full_name, f"/blob/{revision}/{quote(name)}"),
            "raw_url": _url(run, full_name, f"/contents/{quote(name)}?ref={revision}&raw=1"),
            "contents_url": _url(run, full_name, f"/contents/{quote(name)}?ref={head}"),
        }
        if previous:
            entry["previous_filename"] = previous
        if "\n@@" in patch or patch.startswith("@@"):  # GitHub's patch starts at the first hunk header
            entry["patch"] = patch[patch.index("@@") :] if patch.startswith("@@") else patch[patch.index("\n@@") + 1 :]
        files.append(entry)
    return files


def pull_files(run, repo, full_name, pull):
    if repo.get("git"):
        head = pull["head"]["sha"]
        base = run.git(full_name, "merge-base", pull["base"]["sha"], head).decode().strip()
        return _files(run, full_name, base, head)
    files = repo.get("files", {}).get(str(pull["number"]))
    if files is None:
        raise Gap()
    return files


def _merged_tree(run, full_name, ours, theirs, *extra):
    """Tree of merging two commits with git's merge machinery; conflicts make the pull request unmergeable."""
    try:
        return run.git(full_name, "merge-tree", "--write-tree", *extra, ours, theirs).decode().split("\n", 1)[0].strip()
    except Gap:
        raise BadRequest("Pull Request is not mergeable: merge conflict", 405) from None


def _merge_commit(run, full_name, pull, method, base, body):
    """Create the commit(s) that merging the pull request adds to its base branch and return the new tip."""
    head = pull["head"]["sha"]
    number = pull["number"]
    title = body.get("commit_title") or None
    message = body.get("commit_message")
    try:
        run.git(full_name, "merge-base", "--is-ancestor", head, base)
    except Gap:
        pass  # the head has commits the base lacks
    else:
        raise BadRequest("Pull Request is not mergeable: the base already contains the head", 405)
    if method == "rebase":
        commits = run.git(full_name, "rev-list", "--reverse", "--topo-order", f"{base}..{head}").decode().split()
        tip = base
        for commit in commits:
            parents = run.git(full_name, "show", "-s", "--format=%P", commit).decode().split()
            origin = parents[0] if parents else None
            extra = (f"--merge-base={origin}",) if origin else ()
            tree = _merged_tree(run, full_name, tip, commit, *extra)
            info = run.git(full_name, "show", "-s", "--format=%an%n%ae%n%aI%n%B", commit).decode().split("\n", 3)
            tip = run.git(full_name, "commit-tree", tree, "-p", tip, "-m", info[3].rstrip("\n"), env=_commit_env(run, (info[0], info[1], info[2]))).decode().strip()
        return tip
    tree = _merged_tree(run, full_name, base, head)
    owner = pull["head"].get("repo", {}).get("owner", {}).get("login") or full_name.split("/")[0]
    if method == "squash":
        subject = f"{title or pull.get('title', '')} (#{number})"
        text = message if message is not None else (pull.get("body") or "")
        parents = ["-p", base]
    else:
        subject = title or f"Merge pull request #{number} from {owner}/{pull['head'].get('ref', '')}"
        text = message if message is not None else pull.get("title", "")
        parents = ["-p", base, "-p", head]
    full = subject + (f"\n\n{text}" if text else "")
    return run.git(full_name, "commit-tree", tree, *parents, "-m", full, env=_commit_env(run)).decode().strip()


def _close_referenced_issues(run, repo, pull):
    """Merging into the default branch closes the issues the pull request says it fixes."""
    if pull["base"]["ref"] != repo.get("repository", {}).get("default_branch", "main"):
        return []
    text = f"{pull.get('title', '')}\n{pull.get('body') or ''}"
    keyword = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:[\w.-]+/[\w.-]+)?#(\d+)"
    closed = []
    for number in dict.fromkeys(re.findall(keyword, text, re.IGNORECASE)):
        issue = repo.get("issues", {}).get(number)
        if issue and issue.get("state") == "open":
            now = run.world["now"]
            issue.update(state="closed", state_reason="completed", closed_at=now, updated_at=now)
            closed.append(int(number))
    return closed


def _base_tip(run, full_name, pull):
    return _git_ref(run, full_name, "refs/heads/" + pull["base"]["ref"])


def sync_pull_bases(run, full_name):
    """An open pull request's base is the current tip of its base branch, as on GitHub."""
    repo = run.repo(full_name)
    if not repo.get("git"):
        return
    for pull in repo.get("pulls", {}).values():
        if pull.get("state") == "open":
            try:
                pull["base"]["sha"] = _base_tip(run, full_name, pull)
            except Gap:
                pass


_PASSING = ("success", "neutral", "skipped")


def pull_mergeability(run, full_name, repo, pull):
    """(mergeable, mergeable_state) of an open pull request, from git and the head's check runs."""
    stored = pull.get("mergeable", True), pull.get("mergeable_state", "clean")
    if pull.get("state") != "open" or not repo.get("git"):
        return stored
    try:
        base = _base_tip(run, full_name, pull)
    except Gap:
        return stored
    head = pull["head"]["sha"]
    try:
        run.git(full_name, "merge-tree", "--write-tree", base, head)
    except Gap:
        return False, "dirty"
    if pull.get("draft"):
        return True, "draft"
    checks = [item for item in repo.get("check_runs", []) if item.get("head_sha") == head]
    if any(item.get("status") != "completed" or item.get("conclusion") not in _PASSING for item in checks):
        return True, "unstable"
    latest = {item["context"]: item for item in repo.get("statuses", []) if item.get("sha") == head}
    if any(item["state"] != "success" for item in latest.values()):
        return True, "unstable"
    return True, "clean"


@repo_route("GET", "/pulls")
def list_pulls(ctx):
    """List pull requests (state, base and head filters, pagination)."""
    items = list(ctx.repo.get("pulls", {}).values())
    state = _one(ctx.query, "state", "open")
    if state != "all":
        items = [p for p in items if p.get("state") == state]
    for field in ("base", "head"):
        wanted = _one(ctx.query, field)
        if wanted:
            items = [p for p in items if p.get(field, {}).get("ref") == str(wanted).split(":")[-1]]
    return _list(_newest_first(items, ctx.query), ctx.query, ctx.run.base_url, ctx.path)


@repo_route("POST", "/pulls")
def create_pull(ctx):
    """Create a pull request, and its pull ref when the repo has git history."""
    run, repo, full_name, body, metadata = ctx.run, ctx.repo, ctx.full_name, ctx.body, ctx.metadata
    _required(body, "title", "head", "base")
    head = _branch_sha(run, repo, full_name, str(body["head"]).split(":")[-1])
    base = _branch_sha(run, repo, full_name, str(body["base"]))
    if head == base:
        raise BadRequest("Validation Failed: no commits between base and head")
    if any(p.get("state") == "open" and p.get("head", {}).get("ref") == body["head"] and p.get("base", {}).get("ref") == body["base"] for p in repo.get("pulls", {}).values()):
        raise BadRequest("Validation Failed: a pull request already exists")
    number = max([0, *map(int, repo.get("pulls", {})), *map(int, repo.get("issues", {}))]) + 1
    pull = _new(
        run,
        "PR",
        number=number,
        title=body["title"],
        body=body.get("body", ""),
        state="open",
        draft=body.get("draft", False),
        merged=False,
        merged_at=None,
        closed_at=None,
        base={"ref": body["base"], "sha": base, "repo": metadata, "label": f"{full_name.split('/')[0]}:{body['base']}"},
        head={"ref": body["head"], "sha": head, "repo": metadata, "label": f"{full_name.split('/')[0]}:{body['head']}"},
        maintainer_can_modify=True,
        mergeable=True,
        mergeable_state="clean",
        labels=[],
        assignees=[],
        requested_reviewers=[],
    )
    pull.update(
        url=_url(run, full_name, f"/pulls/{number}"),
        html_url=_html(run, full_name, f"/pull/{number}"),
        issue_url=_url(run, full_name, f"/issues/{number}"),
        diff_url=_html(run, full_name, f"/pull/{number}.diff"),
        patch_url=_html(run, full_name, f"/pull/{number}.patch"),
    )
    if repo.get("git"):
        run.git(full_name, "update-ref", f"refs/pull/{number}/head", head)
        repo["git"].setdefault("refs", {})[f"refs/pull/{number}/head"] = head
    repo.setdefault("pulls", {})[str(number)] = pull
    _effect(run, "create_pull_request", pull)
    return Reply(201, public(pull))


@repo_route("GET", "/pulls/{number:int}")
def get_pull(ctx, number):
    """A pull request, or its diff or patch when the Accept header asks for one."""
    run, repo, full_name = ctx.run, ctx.repo, ctx.full_name
    pull = _pull(repo, number)
    accept = ctx.headers.get("accept", "")
    if "patch" in accept and repo.get("git"):
        mailbox = run.git(full_name, "format-patch", "--stdout", f"{pull['base']['sha']}..{pull['head']['sha']}")
        return Reply(200, mailbox, {"Content-Type": "text/plain; charset=utf-8"})
    if "diff" in accept or "patch" in accept:
        return Reply(200, _diff(run, full_name, pull), {"Content-Type": "text/plain; charset=utf-8"})
    result = public(pull)
    result["mergeable"], result["mergeable_state"] = pull_mergeability(run, full_name, repo, pull)
    if repo.get("git"):
        result["commits"] = len(run.git(full_name, "rev-list", f"{pull['base']['sha']}..{pull['head']['sha']}").split())
        files = pull_files(run, repo, full_name, pull)
        result.update(changed_files=len(files), additions=sum(file["additions"] for file in files), deletions=sum(file["deletions"] for file in files))
    result.setdefault("comments", sum(_belongs(c, "issue_number", number) for c in repo.get("comments", [])))
    result.setdefault("review_comments", sum(_belongs(c, "pull_number", number) for c in repo.get("review_comments", [])))
    return Reply(200, result)


@repo_route("PATCH", "/pulls/{number:int}")
def update_pull(ctx, number):
    """Update a pull request's title, body, state, base or maintainer setting."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    pull = _pull(repo, number)
    changes = {key: body[key] for key in ("title", "body", "state", "maintainer_can_modify") if key in body}
    if "state" in changes and changes["state"] not in ("open", "closed"):
        raise BadRequest("Validation Failed: state must be open or closed")
    if "title" in changes and (not isinstance(changes["title"], str) or not changes["title"].strip()):
        raise BadRequest("Validation Failed: title is required")
    if (pull.get("merged") or pull.get("merged_at")) and changes.get("state") == "open":
        raise BadRequest("Validation Failed: merged pull requests cannot be reopened")
    if "base" in body:
        base_ref = body["base"]
        base_sha = _branch_sha(run, repo, full_name, "refs/heads/" + base_ref if repo.get("git") else base_ref)
        changes["base"] = {**pull.get("base", {}), "ref": base_ref, "sha": base_sha}
    pull.update(changes, updated_at=run.world["now"])
    if "state" in changes:
        pull["closed_at"] = run.world["now"] if changes["state"] == "closed" else None
    _effect(run, "update_pull_request", pull)
    return Reply(200, public(pull))


@repo_route("GET", "/pulls/{number:int}/files")
def list_pull_files(ctx, number):
    """Files a pull request changes, from the merge base."""
    pull = _pull(ctx.repo, number)
    return _list(pull_files(ctx.run, ctx.repo, ctx.full_name, pull), ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/pulls/{number:int}/commits", needs_git=True)
def list_pull_commits(ctx, number):
    """Commits a pull request adds."""
    pull = _pull(ctx.repo, number)
    shas = ctx.run.git(ctx.full_name, "rev-list", "--reverse", f"{pull['base']['sha']}..{pull['head']['sha']}").decode().split()
    return _list([_git_commit(ctx.run, ctx.full_name, sha) for sha in shas], ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/pulls/{number:int}/merge")
def get_pull_merge_status(ctx, number):
    """204 when the pull request is merged, 404 when not."""
    pull = _pull(ctx.repo, number)
    return Reply(204 if pull.get("merged") else 404)


@repo_route("PUT", "/pulls/{number:int}/merge")
def merge_pull(ctx, number):
    """Merge a pull request (merge, squash or rebase); conflicts return 405."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    pull = _pull(repo, number)
    if pull.get("state") != "open":
        raise BadRequest("Pull Request is not mergeable", 405)
    if body.get("sha") and body["sha"] != pull["head"]["sha"]:
        raise BadRequest("Head branch was modified", 409)
    method = body.get("merge_method", "merge")
    if method not in ("merge", "squash", "rebase"):
        raise BadRequest("Invalid merge method")
    if pull.get("mergeable") is False:
        raise BadRequest("Pull Request is not mergeable", 405)
    if pull.get("draft"):
        raise BadRequest("Draft pull requests cannot be merged; mark the pull request ready for review first", 405)
    sha = pull["head"]["sha"]
    if repo.get("git"):
        branch = "refs/heads/" + pull["base"]["ref"]
        old = _git_ref(run, full_name, branch)
        sha = _merge_commit(run, full_name, pull, method, old, body)
        run.git(full_name, "update-ref", branch, sha, old)
        repo["git"].setdefault("refs", {})[branch] = sha
    now = run.world["now"]
    pull.update(state="closed", merged=True, merged_at=now, closed_at=now, updated_at=now, merge_commit_sha=sha, merged_by=_actor(run))
    closed = _close_referenced_issues(run, repo, pull)
    sync_pull_bases(run, full_name)
    _effect(run, "merge_pull_request", pull)
    if closed:
        run.effect["closed_issues"] = closed
    return Reply(200, {"sha": sha, "merged": True, "message": "Pull Request successfully merged"})


@repo_route("PUT", "/pulls/{number:int}/update-branch", needs_git=True)
def update_pull_branch(ctx, number):
    """Merge the base branch into the pull request's head branch (202); 422 when there is nothing to merge."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    pull = _pull(repo, number)
    if pull.get("state") != "open":
        raise BadRequest("Validation Failed: the pull request is not open", 422)
    if body.get("expected_head_sha") and body["expected_head_sha"] != pull["head"]["sha"]:
        raise BadRequest("Validation Failed: expected head sha didn't match the current head ref", 422)
    head_ref = "refs/heads/" + pull["head"]["ref"]
    head, base = _git_ref(run, full_name, head_ref), _base_tip(run, full_name, pull)
    try:
        run.git(full_name, "merge-base", "--is-ancestor", base, head)
    except Gap:
        pass
    else:
        raise BadRequest("Validation Failed: there are no new commits on the base branch", 422)
    try:
        tree = _merged_tree(run, full_name, head, base)
    except BadRequest:
        raise BadRequest("Validation Failed: merge conflict between base and head", 422) from None
    message = f"Merge branch '{pull['base']['ref']}' into {pull['head']['ref']}"
    sha = run.git(full_name, "commit-tree", tree, "-p", head, "-p", base, "-m", message, env=_commit_env(run)).decode().strip()
    run.git(full_name, "update-ref", head_ref, sha, head)
    run.git(full_name, "update-ref", f"refs/pull/{number}/head", sha)
    refs = repo["git"].setdefault("refs", {})
    refs[head_ref] = refs[f"refs/pull/{number}/head"] = pull["head"]["sha"] = sha
    pull["updated_at"] = run.world["now"]
    _effect(run, "update_pull_branch", pull)
    return Reply(202, {"message": "Updating pull request branch.", "url": _url(run, full_name, f"/pulls/{number}")})


@repo_route("POST", "/pulls/{number:int}/requested_reviewers", add=True)
@repo_route("DELETE", "/pulls/{number:int}/requested_reviewers", add=False)
def change_requested_reviewers(ctx, number, add):
    """Request or withdraw review from users (logins)."""
    pull = _pull(ctx.repo, number)
    if add and pull.get("user", {}).get("login") in ctx.body.get("reviewers", []):
        raise BadRequest("Validation Failed: review cannot be requested from the pull request author")
    _change_people(ctx, pull, "requested_reviewers", ctx.body.get("reviewers", []), add)
    _effect(ctx.run, "request_reviewers" if add else "remove_reviewers", pull)
    return Reply(201 if add else 200, public(pull))


def sync_pull_refs(run, full_name):
    """Pull requests follow their branches: heads, pull refs and bases are refreshed after a ref moves."""
    repo = run.repo(full_name)
    for number, pull in repo.get("pulls", {}).items():
        if pull.get("state") != "open":
            continue
        try:
            head = _git_ref(run, full_name, "refs/heads/" + pull["head"]["ref"])
        except Gap:
            continue
        if head != pull["head"]["sha"]:
            pull["head"]["sha"] = head
            run.git(full_name, "update-ref", f"refs/pull/{number}/head", head)
            repo["git"].setdefault("refs", {})[f"refs/pull/{number}/head"] = head
    sync_pull_bases(run, full_name)


@repo_route("GET", "/pulls/{number:int}/requested_reviewers")
def list_requested_reviewers(ctx, number):
    """People whose review is requested (teams are not modelled)."""
    return Reply(200, {"users": public(_pull(ctx.repo, number).get("requested_reviewers", [])), "teams": []})


@repo_route("GET", "/commits/{ref:path}/pulls", needs_git=True)
def list_commit_pulls(ctx, ref):
    """Pull requests that contain a commit (as head history or merge commit)."""
    run, repo, full_name = ctx.run, ctx.repo, ctx.full_name
    sha = _git_ref(run, full_name, ref)
    found = [
        pull
        for pull in repo.get("pulls", {}).values()
        if pull.get("merge_commit_sha") == sha or pull["head"]["sha"] == sha or sha in run.git(full_name, "rev-list", f"{pull['base']['sha']}..{pull['head']['sha']}").decode().split()
    ]
    return _list(public(_newest_first(found, {})), ctx.query, run.base_url, ctx.path)


def _try_auto_merge(run, full_name, sha):
    """Auto-merge merges a pull request as soon as nothing blocks it: called after checks or statuses change."""
    repo = run.repo(full_name)
    for number, pull in list(repo.get("pulls", {}).items()):
        auto = pull.get("auto_merge")
        if auto and pull.get("state") == "open" and pull["head"]["sha"] == sha and pull_mergeability(run, full_name, repo, pull) == (True, "clean"):
            route = run.route
            serve(run, "PUT", f"/repos/{full_name}/pulls/{number}/merge", {}, {"merge_method": auto.get("merge_method", "merge")}, {})
            run.route = route
            pull["auto_merge"] = None
