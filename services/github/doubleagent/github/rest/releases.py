"""Releases and the tags they create."""

from __future__ import annotations

from urllib.parse import quote

from doubleagent.github.rest.common import _effect, _find, _html, _list, _new, _required, _url, public
from doubleagent.github.rest.refs import _existing_ref, _git_ref
from doubleagent.github.rest.registry import repo_route
from doubleagent.store import BadRequest, Gap, Reply


def _release_view(run, full_name, release):
    ident, tag = release.get("id"), release.get("tag_name", "")
    return {
        "url": _url(run, full_name, f"/releases/{ident}"),
        "html_url": _html(run, full_name, f"/releases/tag/{quote(tag)}"),
        "assets_url": _url(run, full_name, f"/releases/{ident}/assets"),
        "tarball_url": _url(run, full_name, f"/tarball/{quote(tag)}"),
        "upload_url": f"{run.base_url}/api/uploads/repos/{full_name}/releases/{ident}/assets{{?name,label}}",
        "zipball_url": _url(run, full_name, f"/zipball/{quote(tag)}"),
        "assets": [],
        **release,
    }


def latest_release(releases):
    """The release GitHub marks Latest: the one made_latest explicitly, else the newest full release that did not opt out."""
    candidates = [item for item in releases if not item.get("draft") and not item.get("prerelease") and item.get("make_latest") is not False]
    pinned = [item for item in candidates if item.get("make_latest") is True]
    return (pinned or candidates or [None])[-1]


def _make_latest(releases, release, value):
    """Apply make_latest ("true", "false" or "legacy") to a release."""
    if value in (None, "legacy"):
        return
    release["make_latest"] = str(value).lower() == "true"
    if release["make_latest"]:
        for other in releases:
            if other is not release and other.get("make_latest") is True:
                other["make_latest"] = None


def _generated_notes(run, full_name, repo, tag, releases):
    """What GitHub's generate_release_notes writes: the pull requests merged since the previous release."""
    previous = next((item for item in reversed(releases) if item.get("published_at")), None)
    since = previous.get("published_at") if previous else ""
    merged = [pull for pull in repo.get("pulls", {}).values() if pull.get("merged_at") and (pull["merged_at"] >= since or not since)]
    lines = [f"* {pull['title']} by @{pull.get('user', {}).get('login', '')} in {pull.get('html_url', '')}" for pull in sorted(merged, key=lambda p: p["number"])]
    text = "## What's Changed\n" + "\n".join(lines) + ("\n" if lines else "")
    if previous:
        compare = _html(run, full_name, "/compare/" + previous["tag_name"] + "..." + tag)
        text += "\n**Full Changelog**: " + compare
    return text


@repo_route("GET", "/releases")
def list_releases(ctx):
    """List releases."""
    releases = reversed(ctx.repo.get("releases", []))  # newest first
    return _list([_release_view(ctx.run, ctx.full_name, item) for item in releases], ctx.query, ctx.run.base_url, ctx.path)


@repo_route("GET", "/releases/{key:path}")
def get_release(ctx, key):
    """One release: latest, tags/<tag> or an id."""
    releases = ctx.repo.get("releases", [])
    if key == "latest":
        release = latest_release(releases)
    elif key.startswith("tags/"):
        release = next((r for r in releases if r.get("tag_name") == key[5:]), None)
    else:
        release = next((r for r in releases if str(r.get("id")) == key), None)
    if release is None:
        raise Gap()
    return Reply(200, public(_release_view(ctx.run, ctx.full_name, release)))


@repo_route("POST", "/releases")
def create_release(ctx):
    """Create a release; its tag is created at target_commitish (default branch) when it does not exist."""
    run, repo, full_name, body = ctx.run, ctx.repo, ctx.full_name, ctx.body
    _required(body, "tag_name")
    tag = body["tag_name"]
    releases = repo.setdefault("releases", [])
    if any(item.get("tag_name") == tag for item in releases):
        raise BadRequest("Validation Failed: tag_name already_exists")
    target = body.get("target_commitish") or ctx.metadata.get("default_branch", "main")
    draft = bool(body.get("draft", False))
    if not draft:
        _ensure_tag(run, repo, full_name, tag, target)
    notes = body.get("body") or ""
    if body.get("generate_release_notes"):
        generated = _generated_notes(run, full_name, repo, tag, releases)
        notes = f"{notes}\n\n{generated}" if notes else generated
    release = _new(
        run,
        "RE",
        tag_name=tag,
        target_commitish=target,
        name=body.get("name") or tag,
        body=notes,
        draft=draft,
        prerelease=bool(body.get("prerelease", False)),
        assets=[],
        published_at=None if draft else run.world["now"],
    )
    release["author"] = release.pop("user")
    _make_latest(releases, release, body.get("make_latest"))
    releases.append(release)
    _effect(run, "create_release", release)
    return Reply(201, public(_release_view(run, full_name, release)))


def _ensure_tag(run, repo, full_name, tag, target):
    """A published release has a git tag: create it at the target when it does not exist yet."""
    if repo.get("git") and _existing_ref(run, full_name, "refs/tags/" + tag) is None:
        try:
            sha = _git_ref(run, full_name, target)
        except Gap:
            raise BadRequest("Validation Failed: target_commitish is not a branch or commit") from None
        run.git(full_name, "update-ref", "refs/tags/" + tag, sha, "0" * 40)
        repo["git"].setdefault("refs", {})["refs/tags/" + tag] = sha


def _release_by_id(repo, release_id):
    return _find(repo.get("releases", []), release_id)


@repo_route("PATCH", "/releases/{release_id:int}")
def update_release(ctx, release_id):
    """Edit a release (name, body, draft, prerelease, tag_name, target_commitish)."""
    release = _release_by_id(ctx.repo, release_id)
    release.update({key: ctx.body[key] for key in ("tag_name", "name", "body", "draft", "prerelease", "target_commitish") if key in ctx.body})
    _make_latest(ctx.repo["releases"], release, ctx.body.get("make_latest"))
    if ctx.body.get("draft") is False and not release.get("published_at"):
        release["published_at"] = ctx.run.world["now"]
    if not release.get("draft"):
        _ensure_tag(ctx.run, ctx.repo, ctx.full_name, release["tag_name"], release.get("target_commitish") or ctx.metadata.get("default_branch", "main"))
    _effect(ctx.run, "update_release", release)
    return Reply(200, public(_release_view(ctx.run, ctx.full_name, release)))


@repo_route("DELETE", "/releases/{release_id:int}")
def delete_release(ctx, release_id):
    """Delete a release (its tag stays)."""
    release = _release_by_id(ctx.repo, release_id)
    ctx.repo["releases"].remove(release)
    _effect(ctx.run, "delete_release", release)
    return Reply(204)
