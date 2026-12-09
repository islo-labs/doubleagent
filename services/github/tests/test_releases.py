"""Releases, their tags and notes."""

import pytest

from doubleagent.store import BadRequest, Gap
from doubleagent.tests.helpers import call, gql, head


def test_releases_and_labels_are_visible_through_graphql(run):
    data = gql(
        run,
        '{ repository(owner: "acme", name: "widgets") { releases(first: 5) { nodes { tagName name isDraft isPrerelease description url author { login } } } '
        'latestRelease { tagName } release(tagName: "v9") { tagName } labels(first: 10) { nodes { name } } } }',
    )
    repository = data["repository"]
    assert repository["releases"]["nodes"] == [
        {
            "tagName": "v1.0.0",
            "name": "Widget One",
            "isDraft": False,
            "isPrerelease": False,
            "description": "First widgets.",
            "url": f"{run.base_url}/acme/widgets/releases/tag/v1.0.0",
            "author": {"login": "mira"},
        }
    ]
    assert repository["latestRelease"] == {"tagName": "v1.0.0"} and repository["release"] is None
    assert repository["labels"]["nodes"] == [{"name": "bug"}]


def test_releases_carry_urls_and_repository_counts_follow_issues(run):
    release = call(run, "/releases/tags/v1.0.0").data
    assert release["html_url"].endswith("/acme/widgets/releases/tag/v1.0.0")
    assert release["tarball_url"].endswith("/tarball/v1.0.0") and release["assets_url"].endswith(f"/releases/{release['id']}/assets")
    before = call(run, "").data["open_issues_count"]
    call(run, "/issues", "POST", {"title": "One more"})
    assert call(run, "").data["open_issues_count"] == before + 1


def test_releases_can_be_created_edited_and_deleted(run):
    main = call(run, "/git/ref/heads/main").data["object"]["sha"]
    made = call(run, "/releases", "POST", {"tag_name": "v1.1.0", "name": "One point one", "body": "Notes"})
    assert made.status == 201 and made.data["html_url"].endswith("/releases/tag/v1.1.0") and made.data["author"]["login"] == "eval-bot"
    assert call(run, "/git/ref/tags/v1.1.0").data["object"]["sha"] == main
    assert call(run, "/releases/latest").data["tag_name"] == "v1.1.0"
    with pytest.raises(BadRequest, match="already_exists"):
        call(run, "/releases", "POST", {"tag_name": "v1.1.0"})
    edited = call(run, f"/releases/{made.data['id']}", "PATCH", {"prerelease": True, "name": "Renamed"}).data
    assert edited["prerelease"] is True and edited["name"] == "Renamed"
    assert call(run, f"/releases/{made.data['id']}", "DELETE").status == 204
    assert [item["tag_name"] for item in call(run, "/releases").data] == ["v1.0.0"]
    assert call(run, "/git/ref/tags/v1.1.0").status == 200  # deleting a release keeps its tag


def test_draft_release_creates_no_tag(run):
    call(run, "/releases", "POST", {"tag_name": "v2.0.0", "draft": True})
    with pytest.raises(Gap):
        call(run, "/git/ref/tags/v2.0.0")


def test_releases_support_generated_notes_make_latest_and_newest_first_listing(run):
    call(run, "/releases", "POST", {"tag_name": "v1.1.0", "name": "One one"})
    call(run, "/releases", "POST", {"tag_name": "v1.2.0", "generate_release_notes": True, "make_latest": "false"})
    listed = call(run, "/releases").data
    assert [item["tag_name"] for item in listed] == ["v1.2.0", "v1.1.0", "v1.0.0"]
    assert call(run, "/releases/latest").data["tag_name"] == "v1.1.0"
    assert listed[0]["body"] and "v1.2.0" in listed[0]["name"] + listed[0]["body"] and listed[0]["upload_url"].endswith("{?name,label}")
    call(run, f"/releases/{listed[0]['id']}", "PATCH", {"make_latest": "true"})
    assert call(run, "/releases/latest").data["tag_name"] == "v1.2.0"
    latest = gql(run, '{ repository(owner: "acme", name: "widgets") { latestRelease { tagName isLatest } } }')["repository"]["latestRelease"]
    assert latest == {"tagName": "v1.2.0", "isLatest": True}


def test_published_drafts_and_retagged_releases_get_their_tags(run):
    made = call(run, "/releases", "POST", {"tag_name": "v3.0.0", "draft": True}).data
    with pytest.raises(Gap):
        call(run, "/git/ref/tags/v3.0.0")
    call(run, f"/releases/{made['id']}", "PATCH", {"draft": False})
    assert call(run, "/git/ref/tags/v3.0.0").data["object"]["sha"] == head(run)
    call(run, f"/releases/{made['id']}", "PATCH", {"tag_name": "v3.0.1"})
    assert call(run, "/git/ref/tags/v3.0.1").status == 200
