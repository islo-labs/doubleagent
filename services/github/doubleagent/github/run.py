"""GitHub's view of a run: its world, object store and private bare repositories."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from doubleagent.store import Gap, Run, command


class GitHubRun:
    def __init__(self, run: Run, object_root: Path):
        self.core = run
        self.directory = run.directory
        self.world_id = run.world.get("id")
        self.begin()
        self.world.setdefault("now", "2026-01-02T03:04:05Z")
        self.object_root = object_root

    @property
    def world(self):
        return self.core.world

    @world.setter
    def world(self, value):
        self.core.world = value

    @property
    def run_id(self):
        return self.core.run_id

    @property
    def token(self):
        return self.core.token

    @property
    def calls(self):
        return self.core.calls

    @property
    def base_url(self):
        return self.core.base_url

    def begin(self):
        self.routed = False
        self.write = False
        self.route = None
        self.effect = None
        self.gaps = []
        self.body = None

    @property
    def api_url(self):
        return "https://api.github.com" if self.routed else self.base_url + "/api/v3"

    @property
    def web_url(self):
        return "https://github.com" if self.routed else self.base_url

    @property
    def uploads_url(self):
        return "https://uploads.github.com" if self.routed else self.base_url + "/api/uploads"

    @property
    def repos(self) -> dict:
        return self.world["repos"]

    def repo(self, full_name: str) -> dict:
        try:
            return self.repos[full_name]
        except KeyError:
            raise Gap(f"repository {full_name} is not in world {self.world_id}") from None

    def next_id(self) -> int:
        def ids(value):
            if isinstance(value, dict):
                if isinstance(value.get("id"), int):
                    yield value["id"]
                for child in value.values():
                    yield from ids(child)
            elif isinstance(value, list):
                for child in value:
                    yield from ids(child)

        issued = max(max(ids(self.world), default=100), getattr(self, "_issued", 0)) + 1  # ids are never reused after a delete
        self._issued = issued
        return issued

    def node(self, node_id: str) -> tuple[str, dict, dict] | None:
        for repo in self.repos.values():
            for key, typename in (
                ("repository", "Repository"),
                ("issues", "Issue"),
                ("pulls", "PullRequest"),
                ("comments", "IssueComment"),
                ("reviews", "PullRequestReview"),
                ("review_comments", "PullRequestReviewComment"),
                ("check_runs", "CheckRun"),
                ("workflow_runs", "WorkflowRun"),
                ("releases", "Release"),
                ("milestones", "Milestone"),
            ):
                values = repo.get(key, [])
                if key == "repository":
                    values = [values]
                elif isinstance(values, dict):
                    values = values.values()
                for obj in values:
                    if obj.get("node_id") == node_id:
                        return typename, obj, repo
        viewer = self.world.get("viewer", {})
        if viewer.get("node_id") == node_id:
            return "User", viewer, {}
        return None

    def blob(self, value) -> bytes:
        if isinstance(value, bytes):
            return value
        if isinstance(value, str):
            return value.encode()
        if not isinstance(value, dict) or not re.fullmatch(r"[0-9a-f]{64}", value.get("$blob", "")):
            raise Gap("payload is not in this world")
        digest = value["$blob"]
        try:
            data = (self.object_root / digest).read_bytes()
        except OSError:
            raise Gap(f"object sha256:{digest} is not in the object store") from None
        if hashlib.sha256(data).hexdigest() != digest:
            raise Gap(f"object sha256:{digest} failed integrity check")
        return data

    def git_path(self, full_name: str) -> Path:
        self.repo(full_name)
        return self.directory / "git" / (full_name + ".git")

    def git(self, full_name: str, *args: str, input: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
        return command(["git", "--git-dir", str(self.git_path(full_name)), *args], self.directory, input, env)
