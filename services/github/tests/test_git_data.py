"""Refs, tags, commits, compare, contents and the git-data write endpoints."""

import base64
import io
import tarfile

import pytest

from doubleagent.store import BadRequest, Gap
from doubleagent.tests.helpers import REPO, call, commit_edit, gql, head, pull_field

IDENT = {"GIT_COMMITTER_NAME": "Teo", "GIT_COMMITTER_EMAIL": "teo@example.invalid", "GIT_COMMITTER_DATE": "2026-01-02T00:00:00Z"}


def b64(text):
    return base64.b64encode(text.encode()).decode()


def test_branches_and_tags_come_from_git(run):
    names = {branch["name"] for branch in call(run, "/branches").data}
    assert names == {"main", "fix-widget"}
    branch = call(run, "/branches/fix-widget").data
    assert branch["commit"]["sha"] == run.world["repos"]["acme/widgets"]["pulls"]["7"]["head"]["sha"]
    tags = call(run, "/tags").data
    assert [tag["name"] for tag in tags] == ["v1.0.0"]
    main = run.world["repos"]["acme/widgets"]["pulls"]["7"]["base"]["sha"]
    assert tags[0]["commit"]["sha"] == main
    assert call(run, "/git/ref/tags/v1.0.0").data["object"]["sha"] == main
    with pytest.raises(Gap):
        call(run, "/branches/nope")


def test_refs_connection_lists_branches_and_tags(run):
    data = gql(
        run,
        '{ repository(owner: "acme", name: "widgets") { branches: refs(refPrefix: "refs/heads/", first: 10) { totalCount nodes { name target { oid } } } '
        'tags: refs(refPrefix: "refs/tags/", first: 10) { nodes { name } } } }',
    )["repository"]
    assert data["branches"]["totalCount"] == 2 and {node["name"] for node in data["branches"]["nodes"]} == {"main", "fix-widget"}
    assert data["branches"]["nodes"][0]["target"]["oid"]
    assert data["tags"]["nodes"] == [{"name": "v1.0.0"}]


def test_commits_have_authors_linked_to_users(run):
    data = pull_field(run, "commits(first: 5) { nodes { commit { authors(first: 3) { nodes { name email } } author { user { login } } } } }")
    commit = data["commits"]["nodes"][0]["commit"]
    assert commit["authors"]["nodes"][0]["name"] and "@" in commit["authors"]["nodes"][0]["email"]


def test_refs_can_be_moved_with_force_and_pull_requests_follow(run, diverged):
    main = call(run, "/git/ref/heads/main").data["object"]["sha"]
    other = commit_edit(run, diverged["side2"], "README.md", "# New\n", "More")
    call(run, "/git/refs", "POST", {"ref": "refs/heads/extra", "sha": diverged["side2"]})
    moved = call(run, "/git/refs/heads/extra", "PATCH", {"sha": other})
    assert moved.data["object"]["sha"] == other
    with pytest.raises(BadRequest, match="fast forward") as caught:
        call(run, "/git/refs/heads/extra", "PATCH", {"sha": main})
    assert caught.value.status == 422
    assert call(run, "/git/refs/heads/extra", "PATCH", {"sha": main, "force": True}).data["object"]["sha"] == main
    with pytest.raises(BadRequest, match="does not exist"):
        call(run, "/git/refs/heads/missing", "PATCH", {"sha": main})
    call(run, "/git/refs/heads/docs", "PATCH", {"sha": other})
    assert call(run, "/pulls/7").data["head"]["sha"] == other
    assert run.git(REPO, "rev-parse", "refs/pull/7/head").decode().strip() == other


def test_annotated_tags_have_tag_objects_and_peeled_commits(run):
    main = call(run, "/git/ref/heads/main").data["object"]["sha"]
    run.git(REPO, "tag", "-a", "v1.2.0", "-m", "Release one two", main, env=IDENT)
    ref = call(run, "/git/ref/tags/v1.2.0").data
    assert ref["object"]["type"] == "tag"
    tag = call(run, f"/git/tags/{ref['object']['sha']}").data
    assert tag["tag"] == "v1.2.0" and tag["message"].strip() == "Release one two" and tag["tagger"]["name"] == "Teo"
    assert tag["object"] == {"sha": main, "type": "commit", "url": tag["object"]["url"]}
    listed = {item["name"]: item for item in call(run, "/tags").data}
    assert listed["v1.2.0"]["commit"]["sha"] == main and listed["v1.2.0"]["tarball_url"].endswith("/tarball/refs/tags/v1.2.0")
    with pytest.raises(Gap):
        call(run, f"/git/tags/{main}")


def test_tarball_and_zipball_archive_a_ref(run):
    tar = call(run, "/tarball/main")
    assert tar.headers["Content-Type"] == "application/x-gzip"
    names = tarfile.open(fileobj=io.BytesIO(tar.data), mode="r:gz").getnames()
    assert any(name.endswith("/README.md") for name in names) and names[0].startswith("widgets-main")
    assert call(run, "/zipball/v1.0.0").data[:2] == b"PK"
    with pytest.raises(Gap):
        call(run, "/tarball/no-such-ref")


def test_pull_requests_have_patch_format_and_contents_sizes(run):
    patch = call(run, "/pulls/7", headers={"accept": "application/vnd.github.v3.patch"})
    assert isinstance(patch.data, str | bytes) and b"Subject:" in (patch.data if isinstance(patch.data, bytes) else patch.data.encode())
    listing = call(run, "/contents/")
    files = [item for item in listing.data if item["type"] == "file"]
    assert files and all(item["size"] > 0 for item in files)


def test_contents_can_be_created_updated_and_deleted_with_commits(run):
    made = call(run, "/contents/docs/new.txt", "PUT", {"message": "Add doc", "content": b64("hello\n")})
    assert made.status == 201 and made.data["content"]["path"] == "docs/new.txt" and made.data["commit"]["message"] == "Add doc"
    assert base64.b64decode(call(run, "/contents/docs/new.txt").data["content"]) == b"hello\n"
    with pytest.raises(BadRequest, match="sha") as caught:
        call(run, "/contents/docs/new.txt", "PUT", {"message": "Again", "content": b64("two\n")})
    assert caught.value.status == 422
    with pytest.raises(BadRequest) as stale:
        call(run, "/contents/docs/new.txt", "PUT", {"message": "Again", "content": b64("two\n"), "sha": "0" * 40})
    assert stale.value.status == 409
    sha = made.data["content"]["sha"]
    updated = call(run, "/contents/docs/new.txt", "PUT", {"message": "Again", "content": b64("two\n"), "sha": sha})
    assert updated.status == 200 and updated.data["commit"]["parents"][0]["sha"] == made.data["commit"]["sha"]
    assert head(run) == updated.data["commit"]["sha"]
    new_sha = call(run, "/contents/docs/new.txt").data["sha"]
    deleted = call(run, "/contents/docs/new.txt", "DELETE", {"message": "Drop", "sha": new_sha})
    assert deleted.data["content"] is None
    with pytest.raises(Gap):
        call(run, "/contents/docs/new.txt")
    on_branch = call(run, "/contents/branch.txt", "PUT", {"message": "On branch", "content": b64("x"), "branch": "fix-widget"})
    assert call(run, "/git/ref/heads/fix-widget").data["object"]["sha"] == on_branch.data["commit"]["sha"]


def test_a_contents_commit_moves_pull_requests_with_their_branch(run):
    pull_head = call(run, "/pulls/7").data["head"]["ref"]
    done = call(run, "/contents/extra.txt", "PUT", {"message": "More", "content": b64("x"), "branch": pull_head})
    assert call(run, "/pulls/7").data["head"]["sha"] == done.data["commit"]["sha"]


def test_git_data_can_build_a_commit_and_an_annotated_tag(run):
    blob = call(run, "/git/blobs", "POST", {"content": "from api\n"}).data["sha"]
    assert base64.b64decode(call(run, f"/git/blobs/{blob}").data["content"]) == b"from api\n"
    base = call(run, "/git/commits/" + head(run)).data["tree"]["sha"]
    tree = call(run, "/git/trees", "POST", {"base_tree": base, "tree": [{"path": "dir/api.txt", "mode": "100644", "type": "blob", "sha": blob}, {"path": "inline.txt", "content": "inline\n"}]}).data
    assert {item["path"] for item in tree["tree"]} >= {"dir/api.txt", "inline.txt", "README.md"}
    commit = call(
        run, "/git/commits", "POST", {"message": "API commit", "tree": tree["sha"], "parents": [head(run)], "author": {"name": "Ann", "email": "ann@example.test", "date": "2026-01-03T00:00:00Z"}}
    ).data
    assert commit["author"]["name"] == "Ann" and commit["message"] == "API commit"
    call(run, "/git/refs", "POST", {"ref": "refs/heads/api-branch", "sha": commit["sha"]})
    assert base64.b64decode(call(run, "/contents/dir/api.txt", query={"ref": ["api-branch"]}).data["content"]) == b"from api\n"
    tag = call(
        run, "/git/tags", "POST", {"tag": "v9", "message": "Nine", "object": commit["sha"], "type": "commit", "tagger": {"name": "Ann", "email": "ann@example.test", "date": "2026-01-03T00:00:00Z"}}
    )
    assert tag.status == 201 and tag.data["tagger"]["name"] == "Ann" and tag.data["object"]["sha"] == commit["sha"]
    call(run, "/git/refs", "POST", {"ref": "refs/tags/v9", "sha": tag.data["sha"]})
    assert call(run, "/git/ref/tags/v9").data["object"]["type"] == "tag"
    tags = gql(run, '{ repository(owner: "acme", name: "widgets") { ref(qualifiedName: "refs/tags/v9") { target { __typename oid ... on Tag { message target { oid } } } } } }')
    target = tags["repository"]["ref"]["target"]
    assert target["__typename"] == "Tag" and target["oid"] == tag.data["sha"] and target["target"]["oid"] == commit["sha"]
    with pytest.raises(Gap):
        call(run, "/git/trees", "POST", {"tree": [{"path": "d", "type": "tree", "sha": base}]})


def test_git_refs_lists_a_prefix_and_commit_filters_work(run):
    listed = call(run, "/git/refs/heads").data
    assert {item["ref"] for item in listed} == {"refs/heads/main", "refs/heads/fix-widget"}
    assert call(run, "/git/refs/heads/main").data["ref"] == "refs/heads/main"
    with pytest.raises(Gap):
        call(run, "/git/refs/nothing")
    one = call(run, "/contents/guide.txt", "PUT", {"message": "Guide edit", "content": b64("g\n"), "sha": call(run, "/contents/guide.txt").data["sha"]}).data["commit"]
    assert [item["sha"] for item in call(run, "/commits", query={"path": ["guide.txt"]}).data][0] == one["sha"]
    assert len(call(run, "/commits", query={"path": ["guide.txt"]}).data) < len(call(run, "/commits").data)
    assert call(run, "/commits", query={"author": ["nobody-at-all"]}).data == []
    assert call(run, "/commits", query={"since": ["2035-01-01T00:00:00Z"]}).data == []
    assert call(run, "/commits", query={"until": ["2000-01-01T00:00:00Z"]}).data == []


def test_commit_and_compare_support_patch_diff_and_sha_media_types(run, diverged):
    sha = diverged["side2"]
    patch = call(run, f"/commits/{sha}", headers={"accept": "application/vnd.github.v3.patch"})
    assert b"Subject:" in patch.data and b"Describe widgets further" in patch.data
    assert b"diff --git" in call(run, f"/commits/{sha}", headers={"accept": "application/vnd.github.v3.diff"}).data
    assert call(run, f"/commits/{sha}", headers={"accept": "application/vnd.github.sha"}).data == sha.encode()
    assert b"diff --git" in call(run, f"/compare/main...{sha}", headers={"accept": "application/vnd.github.diff"}).data


def test_renames_are_reported_as_renamed(run):
    parent = head(run)
    tree = run.git(REPO, "ls-tree", parent).decode().splitlines()
    entry = next(line for line in tree if line.endswith("guide.txt"))
    blob = entry.split()[2]
    rest = [line for line in tree if not line.endswith("guide.txt")]
    renamed = run.git(REPO, "mktree", input=("\n".join([*rest, f"100644 blob {blob}\tmanual.txt"]) + "\n").encode()).decode().strip()
    new = (
        run.git(REPO, "commit-tree", renamed, "-p", parent, "-m", "Rename guide", env={"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e.x", "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e.x"})
        .decode()
        .strip()
    )
    files = call(run, f"/commits/{new}").data["files"]
    assert len(files) == 1 and files[0]["status"] == "renamed" and files[0]["previous_filename"] == "guide.txt" and files[0]["filename"] == "manual.txt"
    assert "patch" not in files[0]  # a pure rename has no hunks


def test_file_patches_start_at_the_first_hunk(run):
    files = call(run, "/pulls/7/files").data
    assert files and all(item["patch"].startswith("@@") for item in files if "patch" in item)


def test_commit_pulls_lists_pull_requests_containing_a_commit(run):
    pull = call(run, "/pulls/7").data
    found = call(run, f"/commits/{pull['head']['sha']}/pulls").data
    assert [item["number"] for item in found] == [7]
    assert call(run, f"/commits/{head(run)}/pulls").data == [] or all(item["number"] != 7 for item in call(run, f"/commits/{head(run)}/pulls").data)


def test_ref_compare_in_graphql(run, diverged):
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { baseRef { compare(headRef: "docs") { aheadBy behindBy status } } } } }')
    assert data["repository"]["pullRequest"]["baseRef"]["compare"] == {"aheadBy": 2, "behindBy": 1, "status": "DIVERGED"}
    behind = gql(run, '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { headRef { compare(headRef: "main") { aheadBy behindBy status } } } } }')
    result = behind["repository"]["pullRequest"]["headRef"]["compare"]
    assert result == {"aheadBy": 1, "behindBy": 2, "status": "DIVERGED"}
