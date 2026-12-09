"""Repository metadata, settings, topics and people."""

import pytest

from doubleagent.github import rest
from doubleagent.store import BadRequest, Gap
from doubleagent.tests.helpers import call, gql


def test_repository_feature_flags_follow_the_seeded_metadata(run):
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { hasIssuesEnabled hasProjectsEnabled hasWikiEnabled } }')
    assert data["repository"] == {"hasIssuesEnabled": True, "hasProjectsEnabled": True, "hasWikiEnabled": False}


def test_users_and_collaborators_come_from_the_world(run):
    assert rest.serve(run, "GET", "/users/mira", {}, None, {}).data["login"] == "mira"
    with pytest.raises(Gap):
        rest.serve(run, "GET", "/users/nobody", {}, None, {})
    logins = {item["login"]: item for item in call(run, "/collaborators").data}
    assert {"mira", "teo", "eval-bot"} <= set(logins) and logins["eval-bot"]["permissions"]["admin"] is True


def test_small_repository_reads(run):
    assert call(run, "/pulls/7/requested_reviewers").data == {"users": [], "teams": []}
    assert {"mira", "teo", "eval-bot"} <= {item["login"] for item in call(run, "/assignees").data}
    assert isinstance(call(run, "/topics").data["names"], list)
    contributors = call(run, "/contributors").data
    assert contributors and all(item["contributions"] >= 1 for item in contributors)


def test_repository_settings_and_topics_can_be_edited(run):
    shown = call(run, "").data
    assert shown["allow_squash_merge"] is True and shown["topics"] == [] and shown["visibility"] == "public"
    edited = call(run, "", "PATCH", {"description": "New words", "homepage": "https://example.test", "delete_branch_on_merge": True, "has_wiki": True}).data
    assert edited["description"] == "New words" and edited["delete_branch_on_merge"] is True
    assert call(run, "/topics", "PUT", {"names": ["Eval", "gh-fake"]}).data == {"names": ["eval", "gh-fake"]}
    assert call(run, "/topics").data == {"names": ["eval", "gh-fake"]}
    with pytest.raises(BadRequest):
        call(run, "/topics", "PUT", {"names": ["bad topic"]})
    data = gql(run, '{ repository(owner: "acme", name: "widgets") { description visibility squashMergeAllowed deleteBranchOnMerge repositoryTopics(first: 5) { nodes { topic { name } } } } }')[
        "repository"
    ]
    assert data["visibility"] == "PUBLIC" and data["squashMergeAllowed"] is True and data["deleteBranchOnMerge"] is True and data["description"] == "New words"
    assert [node["topic"]["name"] for node in data["repositoryTopics"]["nodes"]] == ["eval", "gh-fake"]
    call(run, "", "PATCH", {"default_branch": "fix-widget"})
    assert call(run, "").data["default_branch"] == "fix-widget"
    with pytest.raises(BadRequest, match="default_branch"):
        call(run, "", "PATCH", {"default_branch": "missing"})
