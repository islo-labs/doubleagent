import base64
import hashlib
import json
import os
import shutil
import ssl
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from doubleagent.store import Gap, command


def client_env(tmp_path, token, url, cert):
    home = tmp_path / "client"
    home.mkdir(exist_ok=True)
    auth = base64.b64encode(("eval-bot:" + token).encode()).decode()
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_SSL_CAINFO": str(cert),
        "SSL_CERT_FILE": str(cert),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{url}/.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth,
        "GIT_AUTHOR_NAME": "Eval",
        "GIT_AUTHOR_EMAIL": "eval@example.invalid",
        "GIT_COMMITTER_NAME": "Eval",
        "GIT_COMMITTER_EMAIL": "eval@example.invalid",
    }


def git(env, *argv, cwd=None, ok=True):
    done = subprocess.run(["git", *map(str, argv)], env=env, cwd=cwd, capture_output=True, text=True, timeout=30)
    if ok:
        assert done.returncode == 0, done.stderr
    return done


def store_digest(path):
    return {str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest() for p in path.rglob("*") if p.is_file()}


def test_git_challenges_then_clone_shallow_fetch_push_are_run_isolated(store, world, https, tls, tmp_path):
    a, b = store.seed(world), store.seed(world)
    context = ssl.create_default_context(cafile=str(tls[0]))
    with pytest.raises(HTTPError) as error:
        urlopen(https + "/acme/widgets.git/info/refs?service=git-upload-pack", context=context)
    assert error.value.code == 401
    assert error.value.headers["WWW-Authenticate"].startswith("Basic ")
    shared_before = store_digest(store.git_root)
    env = client_env(tmp_path, a.token, https, tls[0])
    clone = tmp_path / "clone"
    git(env, "clone", https + "/acme/widgets.git", clone)
    assert "Publish guide" in git(env, "log", "--oneline", cwd=clone).stdout
    git(env, "fetch", "origin", "refs/pull/7/head", cwd=clone)
    assert "fixed" in git(env, "diff", "HEAD...FETCH_HEAD", cwd=clone).stdout
    shallow = tmp_path / "shallow"
    git(env, "clone", "--depth", "1", https + "/acme/widgets.git", shallow)
    assert git(env, "rev-list", "--count", "HEAD", cwd=shallow).stdout.strip() == "1"
    (clone / "only-a.txt").write_text("run A push\n")
    git(env, "add", "only-a.txt", cwd=clone)
    git(env, "commit", "-m", "Run A change", cwd=clone)
    new_sha = git(env, "rev-parse", "HEAD", cwd=clone).stdout.strip()
    git(env, "push", "origin", "HEAD:refs/heads/only-a", cwd=clone)
    assert a.git("acme/widgets", "rev-parse", "refs/heads/only-a").decode().strip() == new_sha
    with pytest.raises(Gap):
        b.git("acme/widgets", "cat-file", "-e", new_sha)
    assert store_digest(store.git_root) == shared_before
    writes = [c for c in a.calls if c["write"]]
    assert writes and any(c["request"]["path"].endswith("git-receive-pack") and c["ok"] for c in writes)
    assert a.token not in json.dumps(a.calls)
    # Branches are unprotected, so a force-push that rewinds one is accepted, as on GitHub.
    git(env, "reset", "--hard", "HEAD~1", cwd=clone)
    rewound = git(env, "rev-parse", "HEAD", cwd=clone).stdout.strip()
    git(env, "push", "--force", "origin", "HEAD:refs/heads/only-a", cwd=clone)
    assert a.git("acme/widgets", "rev-parse", "refs/heads/only-a").decode().strip() == rewound != new_sha


def test_only_selected_commit_closures_materialized(store, world):
    # Add a later commit to the shared store. The old world cannot read that SHA.
    repo = world["repos"]["acme/widgets"]
    source = store.git_root / "acme/widgets.git"
    sha = repo["git"]["commits"][0]
    tree = command(["git", "--git-dir", str(source), "rev-parse", sha + "^{tree}"], store.root).decode().strip()
    env = {"PATH": "/usr/bin:/bin", "GIT_AUTHOR_NAME": "Future", "GIT_AUTHOR_EMAIL": "future@example.invalid", "GIT_COMMITTER_NAME": "Future", "GIT_COMMITTER_EMAIL": "future@example.invalid"}
    future = subprocess.run(["git", "--git-dir", str(source), "commit-tree", tree, "-p", sha, "-m", "Future"], env=env, capture_output=True, check=True).stdout.decode().strip()
    a = store.seed(world)
    with pytest.raises(Gap):
        a.git("acme/widgets", "cat-file", "-e", future)
    command(["git", "--git-dir", str(source), "cat-file", "-e", future], store.root)


def test_real_gh_pr_checkout(run, https, tls, tmp_path):
    gh = os.environ.get("GH_TEST_BIN", "/tmp/gh_2.102.0_linux_amd64/bin/gh")
    if not Path(gh).exists():
        gh = shutil.which("gh")
    assert gh, "install pinned gh with scripts/install_gh.sh"
    env = client_env(tmp_path, run.token, https, tls[0])
    env.update(GH_HOST=https.removeprefix("https://"), GH_TOKEN=run.token, GH_ENTERPRISE_TOKEN=run.token, GH_PROMPT_DISABLED="1")
    clone = tmp_path / "checkout"
    git(env, "clone", https + "/acme/widgets.git", clone)
    # gh drops ports while parsing git remotes. Keep its remote host filter portless;
    # -R supplies the API origin, while git retains the actual HTTPS remote port.
    host_port = env["GH_HOST"]
    env["GH_HOST"] = "localhost"
    done = subprocess.run([gh, "pr", "checkout", "7", "-R", host_port + "/acme/widgets"], env=env, cwd=clone, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    expected = run.repo("acme/widgets")["pulls"]["7"]["head"]["sha"]
    assert git(env, "rev-parse", "HEAD", cwd=clone).stdout.strip() == expected


def test_git_obtains_run_credentials_after_basic_challenge(run, https, tls, tmp_path):
    env = client_env(tmp_path, run.token, https, tls[0])
    env.update(DA_RUN_TOKEN=run.token, GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0='!f() { printf "username=eval\\npassword=%s\\n" "$DA_RUN_TOKEN"; }; f')
    git(env, "clone", https + "/acme/widgets.git", tmp_path / "challenged-clone")
    assert any(call["request"]["path"].endswith("git-upload-pack") for call in run.calls)
    env["GIT_SSH_COMMAND"] = "false"
    refused = git(env, "ls-remote", "git@github.com:acme/widgets.git", ok=False)
    assert refused.returncode != 0 and "Could not read from remote repository" in refused.stderr


@pytest.fixture
def pushed_feature(run, https, tls, tmp_path):
    env = client_env(tmp_path, run.token, https, tls[0])
    clone = tmp_path / "feature"
    git(env, "clone", "--branch", "fix-widget", https + "/acme/widgets.git", clone)
    (clone / "proof.txt").write_text("new PR file\n")
    git(env, "add", "proof.txt", cwd=clone)
    git(env, "commit", "-m", "Update the PR", cwd=clone)
    git(env, "push", "origin", "HEAD:refs/heads/fix-widget", cwd=clone)
    return git(env, "rev-parse", "HEAD", cwd=clone).stdout.strip()


def test_branch_push_advances_pull_ref_with_api_head(run, pushed_feature):
    assert run.repo("acme/widgets")["pulls"]["7"]["head"]["sha"] == pushed_feature
    assert run.git("acme/widgets", "rev-parse", "refs/pull/7/head").decode().strip() == pushed_feature


@pytest.mark.parametrize("protocol", ["REST", "GraphQL"])
def test_branch_push_updates_seeded_pr_file_reads(run, pushed_feature, protocol):
    if protocol == "REST":
        from doubleagent.github.rest import serve

        reply = serve(run, "GET", "/repos/acme/widgets/pulls/7/files", {}, {}, {})
        paths = [entry["filename"] for entry in reply.data]
    else:
        from doubleagent.github.graphql import serve

        reply = serve(run, {"query": '{repository(owner:"acme",name:"widgets"){pullRequest(number:7){files(first:100){nodes{path}}}}}'})
        assert not reply.data.get("errors")
        paths = [entry["path"] for entry in reply.data["data"]["repository"]["pullRequest"]["files"]["nodes"]]
    assert set(paths) == {"widget.txt", "proof.txt"}


def test_rejected_multi_ref_push_restores_all_refs_and_api_state(run, https, tls, tmp_path):
    import copy

    env = client_env(tmp_path, run.token, https, tls[0])
    clone = tmp_path / "partial"
    git(env, "clone", "--branch", "fix-widget", https + "/acme/widgets.git", clone)
    before_refs = run.git("acme/widgets", "show-ref")
    before_world = copy.deepcopy(run.world)
    # The first ref is acceptable; deleting the default branch is refused, so the whole request must roll back.
    pushed = git(env, "push", "origin", "HEAD:refs/heads/accepted-despite-failure", ":refs/heads/main", cwd=clone, ok=False)
    assert pushed.returncode != 0
    assert any(call["write"] and not call["ok"] for call in run.calls)
    assert run.world == before_world
    assert run.git("acme/widgets", "show-ref") == before_refs


def test_receive_pack_backend_failure_rolls_back_refs(run, https, tls, tmp_path, monkeypatch):
    env = client_env(tmp_path, run.token, https, tls[0])
    clone = tmp_path / "backend-failure"
    git(env, "clone", "--branch", "fix-widget", https + "/acme/widgets.git", clone)
    before = run.git("acme/widgets", "show-ref")
    original = subprocess.run

    def timeout_after_backend(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("env", {}).get("PATH_INFO", "").endswith("/git-receive-pack"):
            raise subprocess.TimeoutExpired(args[0], 60)
        return result

    monkeypatch.setattr(subprocess, "run", timeout_after_backend)
    result = git(env, "push", "origin", "HEAD:refs/heads/backend-failed", cwd=clone, ok=False)
    assert result.returncode != 0
    assert run.git("acme/widgets", "show-ref") == before
    assert any(call["write"] and not call["ok"] and call["status"] == 503 for call in run.calls)


@pytest.mark.parametrize("protocol", ["REST", "GraphQL"])
def test_pr_file_totals_follow_pushed_head(run, pushed_feature, protocol):
    if protocol == "REST":
        from doubleagent.github.rest import serve

        pull = serve(run, "GET", "/repos/acme/widgets/pulls/7", {}, {}, {}).data
        totals = pull["changed_files"], pull["additions"], pull["deletions"]
    else:
        from doubleagent.github.graphql import serve

        reply = serve(run, {"query": '{repository(owner:"acme",name:"widgets"){pullRequest(number:7){changedFiles additions deletions}}}'})
        assert not reply.data.get("errors")
        pull = reply.data["data"]["repository"]["pullRequest"]
        totals = pull["changedFiles"], pull["additions"], pull["deletions"]
    assert totals == (2, 2, 1)


def test_pr_diff_uses_pushed_head_instead_of_seeded_projection(run, pushed_feature):
    from doubleagent.github.rest import serve

    run.repo("acme/widgets")["pulls"]["7"]["diff"] = "stale seeded diff"
    reply = serve(run, "GET", "/repos/acme/widgets/pulls/7", {}, {}, {"accept": "application/vnd.github.diff"})
    assert b"proof.txt" in reply.data
