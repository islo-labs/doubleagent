import copy
import subprocess
import sys
from pathlib import Path
from urllib.request import Request, urlopen

import pytest
from test_core import request

import doubleagent.github.rest  # noqa: F401  (registers every router)
from doubleagent.github.rest import registry as rest
from doubleagent.store import Gap

SAMPLES = {"": "x", "int": "1", "path": "a/b", "sha": "a" * 40, "repo": "o/r"}


def sample_path(template: str) -> str:
    return rest._PARAM.sub(lambda match: SAMPLES[match.group(2) or ""], template)


def test_every_route_is_reachable_and_not_shadowed():
    assert rest.ROUTES
    for item in rest.ROUTES:
        path = sample_path(item.template)
        # Path parameters are greedy, so compare templates only where the sample is unambiguous.
        found = rest.match_route(item.method, path)
        assert found is not None, f"{item.method} {item.template} does not match its own sample {path}"
        assert found[0].template == item.template, f"{item.method} {item.template} is shadowed by {found[0].template}"


def test_no_duplicate_routes_and_every_handler_is_documented():
    keys = [(item.method, item.template) for item in rest.ROUTES]
    assert len(keys) == len(set(keys))
    assert all(item.summary for item in rest.ROUTES), [item.template for item in rest.ROUTES if not item.summary]
    with pytest.raises(ValueError):
        rest.route("GET", "/user")(lambda ctx: None)


@pytest.mark.parametrize(
    "method,path,handler,params",
    [
        ("GET", "/repos/acme/widgets/commits/main", "get_commit", {"ref": "main"}),
        ("GET", "/repos/acme/widgets/commits/feature/x", "get_commit", {"ref": "feature/x"}),
        ("GET", "/repos/acme/widgets/git/commits/main", "get_commit", {"ref": "main"}),
        ("GET", "/repos/acme/widgets/commits/main/check-runs", "get_commit_checks", {"ref": "main"}),
        ("GET", "/repos/acme/widgets/commits/feature/x/statuses", "get_commit_checks", {"ref": "feature/x"}),
        ("GET", "/repos/acme/widgets/commits", "list_commits", {}),
        ("GET", "/repos/acme/widgets/compare/main...fix-widget", "compare_commits", {"base": "main", "head": "fix-widget"}),
        ("GET", "/repos/acme/widgets/pulls/7/reviews/3/comments", "list_review_comments", {"number": "7", "review_id": "3"}),
        ("GET", "/repos/acme/widgets/actions/runs/5/attempts/2/jobs", "list_workflow_run_children", {"run_id": "5", "attempt": "2"}),
        ("GET", "/repos/acme/widgets/actions/workflows/.github/workflows/ci.yml", "get_workflow", {"value": ".github/workflows/ci.yml"}),
        ("GET", "/repos/acme/widgets/contents", "get_contents", {}),
        ("GET", "/repos/acme/widgets/contents/src/app.py", "get_contents", {"file_path": "src/app.py"}),
        ("GET", "/repos/acme/widgets/releases/tags/v1", "get_release", {"key": "tags/v1"}),
        ("HEAD", "/repos/acme/widgets/pulls", "list_pulls", {}),
        ("GET", "/repos/acme/widgets/pulls/", "list_pulls", {}),
        ("GET", "/repos/acme%2Fwidgets/pulls", "list_pulls", {}),
    ],
)
def test_specific_templates_win_and_parameters_are_extracted(method, path, handler, params):
    found = rest.match_route(method, path)
    assert found is not None
    matched, extracted = found
    assert matched.handler.__name__ == handler
    extracted.pop("repo", None)
    assert extracted == params


def test_stacked_templates_pass_their_fixed_arguments():
    plain = rest.match_route("GET", "/repos/acme/widgets/commits/main")[0]
    git_object = rest.match_route("GET", "/repos/acme/widgets/git/commits/main")[0]
    assert plain.handler is git_object.handler
    assert (plain.fixed, git_object.fixed) == ({"git_object": False}, {"git_object": True})
    assert rest.match_route("GET", "/repos/acme/widgets/pulls/comments/4")[0].fixed == {"kind": "pulls"}
    assert rest.match_route("GET", "/repos/acme/widgets/issues/comments/4")[0].fixed == {"kind": "issues"}


@pytest.mark.parametrize(
    "method,path",
    [
        ("DELETE", "/repos/acme/widgets/pulls/7"),
        ("POST", "/repos/acme/widgets/commits"),
        ("PUT", "/repos/acme/widgets/issues/7/comments"),
        ("GET", "/repos/acme/widgets/pulls/abc"),
        ("GET", "/repos/acme/widgets/git/blobs/not-a-sha"),
        ("GET", "/repos/acme"),
        ("GET", "/nothing"),
    ],
)
def test_unrouted_requests_are_gaps_with_a_reason(run, method, path):
    with pytest.raises(Gap, match="no REST route"):
        rest.serve(run, method, path, {}, None, {})
    assert run.route is None


def test_unknown_repository_is_a_gap_before_routing(run):
    with pytest.raises(Gap, match="not in world"):
        rest.serve(run, "GET", "/repos/nobody/none/not-a-route", {}, None, {})


def test_git_only_routes_are_gaps_in_sparse_worlds_and_name_the_route(store, world):
    sparse = copy.deepcopy(world)
    for repo in sparse["repos"].values():
        repo.pop("git", None)
    run = store.seed(sparse)
    with pytest.raises(Gap, match="no git history"):
        rest.serve(run, "GET", "/repos/acme/widgets/commits", {}, None, {})
    assert run.route == "/repos/{repo}/commits"
    # Seeded projections keep working without git.
    assert rest.serve(run, "GET", "/repos/acme/widgets/contents/README.md", {}, None, {}).status == 200
    assert run.route == "/repos/{repo}/contents/{file_path}"


def test_call_log_records_the_route_template_for_every_protocol(run, http):
    assert request(http, "/api/v3/repos/acme/widgets/pulls/7", run.token)[0] == 200
    assert request(http, "/api/v3/repos/acme/widgets/commits/main/check-runs", run.token)[0] == 200
    assert request(http, "/api/v3/repos/acme/widgets/pulls/999", run.token)[0] == 404
    assert request(http, "/api/v3/repos/acme/widgets/not-a-route", run.token)[0] == 404
    assert request(http, "/api/v3/nothing", run.token)[0] == 404
    assert request(http, "/api/graphql", run.token, {"query": "{ viewer { login } }"})[0] == 200
    urlopen(Request(http + "/acme/widgets.git/info/refs?service=git-upload-pack", headers={"Authorization": "Bearer " + run.token})).read()
    routes = [call["route"] for call in run.calls]
    assert routes == ["/repos/{repo}/pulls/{number}", "/repos/{repo}/commits/{ref}/check-runs", "/repos/{repo}/pulls/{number}", None, None, "/api/graphql", "/{owner}/{repo}.git/info/refs"]
    missing_object, unrouted = run.calls[2], run.calls[3]
    assert missing_object["kind"] == unrouted["kind"] == "unsupported"
    assert missing_object["gap"] == ["no data for /repos/{repo}/pulls/{number}"]
    assert "no REST route" in unrouted["gap"][0] and "/not-a-route" in unrouted["gap"][0]


def test_docs_route_table_is_current():
    script = Path(__file__).resolve().parent.parent / "scripts" / "list_routes.py"
    done = subprocess.run([sys.executable, str(script), "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
