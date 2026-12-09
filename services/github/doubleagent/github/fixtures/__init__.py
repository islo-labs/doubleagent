"""Build the invented fixture and its deterministic shared git/object stores."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import subprocess
import tempfile
import zipfile
from pathlib import Path

from doubleagent.store import command

WORKFLOW_PATH = ".github/workflows/test.yml"
WORKFLOW = """name: Widget CI
on: pull_request
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Check widgets
        run: test "$(cat widget.txt)" = blue
"""


def build(root: Path) -> dict:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    git_root, objects = root / "git", root / "objects"
    shared = git_root / "acme/widgets.git"
    shared.parent.mkdir(parents=True, exist_ok=True)
    objects.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="da-fixture-") as tmp:
        work = Path(tmp)

        def git(*args: str) -> str:
            return command(["git", "-C", str(work), *args], work).decode().strip()

        git("init", "--initial-branch=main")

        def write_tree(files: dict[str, str]) -> str:
            # Group by first path segment so directories become subtrees.
            direct: dict[str, str] = {}
            nested: dict[str, dict[str, str]] = {}
            for path, content in files.items():
                head, _, rest = path.partition("/")
                if rest:
                    nested.setdefault(head, {})[rest] = content
                else:
                    direct[head] = content
            entries = []
            for name, content in direct.items():
                sha = command(["git", "-C", str(work), "hash-object", "-w", "--stdin"], work, content.encode()).decode().strip()
                entries.append((name, f"100644 blob {sha}\t{name}\n"))
            for name, children in nested.items():
                entries.append((name + "/", f"040000 tree {write_tree(children)}\t{name}\n"))
            lines = [line for _, line in sorted(entries)]
            return command(["git", "-C", str(work), "mktree"], work, "".join(lines).encode()).decode().strip()

        def commit(files: dict[str, str], parent: str | None, message: str, minute: int) -> str:
            tree = write_tree({**files, WORKFLOW_PATH: WORKFLOW})
            from doubleagent.store import git_env

            env = git_env(work) | {
                "GIT_AUTHOR_NAME": "Mira",
                "GIT_AUTHOR_EMAIL": "mira@example.invalid",
                "GIT_COMMITTER_NAME": "Mira",
                "GIT_COMMITTER_EMAIL": "mira@example.invalid",
                "GIT_AUTHOR_DATE": f"2026-01-01T00:{minute:02}:00Z",
                "GIT_COMMITTER_DATE": f"2026-01-01T00:{minute:02}:00Z",
            }
            argv = ["git", "-C", str(work), "commit-tree", tree, "-m", message]
            if parent:
                argv.extend(["-p", parent])
            return subprocess.run(argv, env=env, capture_output=True, check=True).stdout.decode().strip()

        initial = commit({"README.md": "# Widgets\n", "widget.txt": "old\n"}, None, "Initial widgets", 0)
        merged = commit({"README.md": "# Widgets\n", "widget.txt": "old\n", "guide.txt": "Widget guide\n"}, initial, "Add guide", 1)
        main = commit({"README.md": "# Widgets\n", "widget.txt": "old\n", "guide.txt": "Widget guide\n"}, merged, "Publish guide", 2)
        feature = commit({"README.md": "# Widgets\n", "widget.txt": "fixed\n", "guide.txt": "Widget guide\n"}, main, "Fix flicker", 3)
        replacements = {
            "<initial>": initial,
            "<main>": main,
            "<feature>": feature,
            "<merged>": merged,
            "<widget_blob>": git("rev-parse", f"{feature}:widget.txt"),
            "<guide_blob>": git("rev-parse", f"{merged}:guide.txt"),
        }
        for ref, sha in (("refs/heads/main", main), ("refs/heads/fix-widget", feature), ("refs/pull/7/head", feature), ("refs/pull/8/head", merged), ("refs/tags/v1.0.0", main)):
            git("update-ref", ref, sha)
        if not shared.exists():
            command(["git", "clone", "--bare", "--no-hardlinks", str(work), str(shared)], work)
            for ref in ("refs/pull/7/head", "refs/pull/8/head"):
                command(["git", "--git-dir", str(shared), "update-ref", ref, git("rev-parse", ref)], work)
        else:
            for sha in (main, feature, merged):
                command(["git", "--git-dir", str(shared), "cat-file", "-e", sha], work)
        text = (Path(__file__).parent / "widgets.json").read_text()
        for placeholder, sha in replacements.items():
            text = text.replace(placeholder, sha)
        world = json.loads(text)
        repo = world["repos"]["acme/widgets"]
        for path in ("README.md", "widget.txt", "guide.txt", WORKFLOW_PATH):
            data = command(["git", "-C", str(work), "show", f"{main}:{path}"], work)
            repo["contents"][path] = {
                "type": "file",
                "encoding": "base64",
                "size": len(data),
                "name": path,
                "path": path,
                "content": base64.b64encode(data).decode(),
                "sha": git("rev-parse", f"{main}:{path}"),
                "url": f"https://api.github.com/repos/acme/widgets/contents/{path}",
                "html_url": f"https://github.com/acme/widgets/blob/main/{path}",
                "download_url": f"https://api.github.com/repos/acme/widgets/contents/{path}?raw=1",
            }
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        info = zipfile.ZipInfo("report.txt", (2026, 1, 1, 0, 0, 0))
        output.writestr(info, "Widget test failed\n")
    run_archive = io.BytesIO()
    with zipfile.ZipFile(run_archive, "w") as output:
        info = zipfile.ZipInfo("test/1_Check widgets.txt", (2026, 1, 1, 0, 0, 0))
        output.writestr(info, "2026-01-02T00:00:01Z AssertionError: expected blue\n")
    log = b"2026-01-02T00:00:00Z ##[group]Check widgets\n2026-01-02T00:00:01Z AssertionError: expected blue\n2026-01-02T00:00:02Z ##[endgroup]\n"
    payloads = {"runlog": run_archive.getvalue(), "log": log, "artifact": archive.getvalue()}

    def resolve(value):
        if isinstance(value, dict):
            if "$fixture_blob" in value:
                data = payloads[value["$fixture_blob"]]
                digest = hashlib.sha256(data).hexdigest()
                (objects / digest).write_bytes(data)
                return {"$blob": digest}
            return {key: resolve(child) for key, child in value.items()}
        if isinstance(value, list):
            return [resolve(child) for child in value]
        return value

    world = resolve(world)
    (root / "world.json").write_text(json.dumps(world, indent=2) + "\n")
    return world
