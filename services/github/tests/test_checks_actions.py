"""Commit statuses, check runs, workflow runs, jobs and artifacts."""

import pytest

from doubleagent.store import BadRequest, Gap
from doubleagent.tests.helpers import REPO, call, gql


def test_artifacts_advertise_a_download_url_that_serves_the_archive(run):
    listed = call(run, "/actions/artifacts").data["artifacts"][0]
    assert listed["archive_download_url"].endswith("/repos/acme/widgets/actions/artifacts/51/zip")
    assert call(run, "/actions/artifacts/51").data["archive_download_url"] == listed["archive_download_url"]
    assert call(run, "/actions/runs/31/artifacts").data["artifacts"][0]["archive_download_url"] == listed["archive_download_url"]
    assert call(run, "/actions/artifacts/51/zip").data.startswith(b"PK")


def test_workflows_are_derived_from_runs_and_resolve_by_id_path_or_file_name(run):
    workflows = call(run, "/actions/workflows").data["workflows"]
    assert [(w["id"], w["name"], w["path"]) for w in workflows] == [(21, "Widget CI", ".github/workflows/test.yml")]
    for key in ("21", ".github/workflows/test.yml", "test.yml"):
        assert call(run, f"/actions/workflows/{key}").data["id"] == 21
    runs = call(run, "/actions/workflows/test.yml/runs").data
    assert [item["id"] for item in runs["workflow_runs"]] == [31]
    with pytest.raises(Gap):
        call(run, "/actions/workflows/other.yml/runs")


def test_run_list_filters_by_branch(run):
    assert call(run, "/actions/runs", query={"branch": ["fix-widget"]}).data["total_count"] == 1
    assert call(run, "/actions/runs", query={"branch": ["main"]}).data["total_count"] == 0


def test_workflow_file_is_in_the_repository_history(run):
    text = call(run, "/contents/.github/workflows/test.yml", headers={"accept": "application/vnd.github.raw"}).data
    assert b"Check widgets" in text and b"widget.txt" in text


def test_check_run_and_annotations_are_readable(run):
    assert call(run, "/check-runs/61").data["name"] == "widget-tests"
    assert call(run, "/check-runs/61/annotations").data == []
    with pytest.raises(Gap):
        call(run, "/check-runs/999/annotations")


def test_an_actions_job_id_names_its_check_run(run):
    assert call(run, "/check-runs/41/annotations").data == []
    assert call(run, "/check-runs/41").data["id"] in (41, 61)


def test_combined_status_is_pending_without_commit_statuses(run):
    head = call(run, "/pulls/7").data["head"]["sha"]
    assert call(run, f"/commits/{head}/status").data["state"] == "pending"


def test_statuses_and_check_runs_can_be_created_and_drive_auto_merge(run):
    pull = call(run, "/pulls/7").data
    sha = pull["head"]["sha"]
    node = pull["node_id"]
    assert pull["mergeable_state"] == "unstable"  # the seeded head carries a failing check
    call(run, "/pulls/7/reviews", "POST", {"body": "ok", "event": "COMMENT"})
    status = call(run, f"/statuses/{sha}", "POST", {"state": "pending", "context": "ci/eval", "description": "running"})
    assert status.status == 201 and status.data["context"] == "ci/eval"
    combined = call(run, f"/commits/{sha}/status").data
    assert combined["state"] == "pending" and combined["statuses"][0]["context"] == "ci/eval"
    rollup = gql(
        run,
        '{ repository(owner: "acme", name: "widgets") { pullRequest(number: 7) { statusCheckRollup { state contexts(first: 10) { nodes { __typename ... on StatusContext { context state } } } } } } }',
    )
    nodes = rollup["repository"]["pullRequest"]["statusCheckRollup"]["contexts"]["nodes"]
    assert {"__typename": "StatusContext", "context": "ci/eval", "state": "PENDING"} in nodes
    call(run, f"/statuses/{sha}", "POST", {"state": "success", "context": "ci/eval"})
    assert call(run, f"/commits/{sha}/status").data["state"] == "success"
    created = call(run, "/check-runs", "POST", {"name": "build", "head_sha": sha, "status": "in_progress"})
    assert created.status == 201 and created.data["status"] == "in_progress"
    call(run, f"/check-runs/{created.data['id']}", "PATCH", {"status": "completed", "conclusion": "success", "output": {"title": "ok", "summary": "fine"}})
    assert call(run, f"/check-runs/{created.data['id']}").data["conclusion"] == "success"
    with pytest.raises(BadRequest):
        call(run, "/check-runs", "POST", {"name": "bad", "head_sha": sha, "status": "completed"})
    with pytest.raises(BadRequest):
        call(run, f"/statuses/{sha}", "POST", {"state": "bogus"})
    # The seeded failing check keeps the pull request unstable, so auto-merge waits; once that check passes it merges.
    gql(run, "mutation($i: ID!) { enablePullRequestAutoMerge(input: {pullRequestId: $i, mergeMethod: SQUASH}) { pullRequest { autoMergeRequest { mergeMethod } } } }", i=node)
    failing = next(item for item in run.repos[REPO]["check_runs"] if item["head_sha"] == sha and item.get("conclusion") == "failure")
    call(run, f"/check-runs/{failing['id']}", "PATCH", {"status": "completed", "conclusion": "success"})
    merged = call(run, "/pulls/7").data
    assert merged["merged"] is True and merged["state"] == "closed"
