"""Finding objects: repositories, nodes, commits, refs, threads, search, rollups."""

from __future__ import annotations

from graphql import GraphQLError

from doubleagent.github import search
from doubleagent.github.graphql.support import _connection, _wrap
from doubleagent.github.rest.common import known_users
from doubleagent.github.rest.refs import _git_ref, _tag_view
from doubleagent.store import Gap


class Lookup:
    """Finding objects: repositories, nodes, commits, refs, threads, search, rollups."""

    def missing(self, message):
        self.run.gaps.append(message)
        raise GraphQLError(message, extensions={"type": "NOT_FOUND"})

    def repository(self, name):
        try:
            repo = self.run.repo(name)
        except Gap:
            return self.missing(f"Could not resolve to a Repository with the name '{name}'.")
        return _wrap("Repository", repo.get("repository", {}), name)

    def lookup(self, repo, kind, number):
        obj = self.run.repo(repo).get("pulls" if kind == "PullRequest" else "issues", {}).get(str(number))
        if obj is None:
            return self.missing(f"Could not resolve to a {kind} with the number {number} in {repo}.")
        return _wrap(kind, obj, repo)

    def node(self, node_id):
        found = self.run.node(node_id)
        if found:
            kind, obj, repo = found
            if isinstance(repo, dict):
                repo = next((name for name, value in self.run.repos.items() if value is repo or value.get("repository") is repo), None)
            return _wrap(kind, obj, repo)
        if node_id.startswith("Thread_"):  # review threads are identified by the comment that started them
            for name, repo in self.run.repos.items():
                parent = next((item for item in repo.get("review_comments", []) if f"Thread_{item['id']}" == node_id), None)
                if parent:
                    return self.thread(name, parent)
        # Commit IDs are synthesized from a seeded repository and a real object.
        if node_id.startswith("Commit:"):
            _, repo, sha = node_id.split(":", 2)
            return self.commit(repo, sha)
        return self.missing(f"Could not resolve to a node with the global id '{node_id}'.")

    def commit(self, repo, sha):
        try:
            raw = self.run.git(repo, "show", "-s", "--format=%H%n%B%n%x00%aI%n%cI%n%an%n%ae%n%cn%n%ce", "--end-of-options", sha).decode()
        except Gap:
            return self.missing(f"Could not resolve to a commit '{sha}' in {repo}.")
        oid, message = raw.split("\n", 1)
        message, dates = message.split("\x00", 1)
        authored, committed, author_name, author_email, committer_name, committer_email = (dates.strip("\n").split("\n") + [""] * 6)[:6]
        author = self.actor(author_name, author_email, authored)
        committer = self.actor(committer_name, committer_email, committed)
        return _wrap(
            "Commit",
            {
                "oid": oid,
                "node_id": f"Commit:{repo}:{oid}",
                "message": message.rstrip(),
                "authoredDate": authored,
                "committedDate": committed,
                "author": author,
                "committer": committer,
                "authors": _connection([author], {}),
            },
            repo,
        )

    def ref_target(self, name, sha):
        """What a ref points at: a commit, or the Tag object of an annotated tag (which in turn targets a commit)."""
        try:
            tag = _tag_view(self.run, name, sha)
        except Gap:
            return self.commit(name, sha)
        return _wrap(
            "Tag",
            {
                "oid": sha,
                "node_id": tag["node_id"],
                "name": tag["tag"],
                "message": tag["message"].rstrip(),
                "tagger": {"name": tag["tagger"]["name"], "email": tag["tagger"]["email"], "date": tag["tagger"]["date"]} if tag["tagger"] else None,
                "target": self.commit(name, tag["object"]["sha"]),
            },
            name,
        )

    def compare(self, name, ref, head_ref):
        """Ref.compare: how far a head branch is ahead of and behind this ref."""
        base = (ref.get("target") or {}).get("oid")
        try:
            head = _git_ref(self.run, name, head_ref)
            ahead = self.run.git(name, "rev-list", f"{base}..{head}").decode().split()
            behind = self.run.git(name, "rev-list", f"{head}..{base}").decode().split()
        except Gap:
            return self.missing(f"Could not resolve to a ref '{head_ref}' in {name}.")
        status = "IDENTICAL" if base == head else "DIVERGED" if ahead and behind else "AHEAD" if ahead else "BEHIND"
        return _wrap(
            "Comparison",
            {
                "aheadBy": len(ahead),
                "behindBy": len(behind),
                "status": status,
                "commits": _connection([self.commit(name, sha) for sha in reversed(ahead)], {}),
                "baseTarget": ref.get("target"),
                "headTarget": self.commit(name, head),
            },
            name,
        )

    def thread(self, name, parent):
        """A review thread: the comment that started it and its replies."""
        repo = self.run.repo(name)
        comments = [item for item in repo.get("review_comments", []) if item["id"] == parent["id"] or item.get("in_reply_to_id") == parent["id"]]
        pull = repo.get("pulls", {}).get(str(parent.get("pull_number")))
        return _wrap(
            "PullRequestReviewThread",
            {
                **parent,
                "node_id": f"Thread_{parent['id']}",
                "isResolved": bool(parent.get("thread_resolved")),
                "resolvedBy": _wrap("User", parent["resolved_by"]) if parent.get("resolved_by") else None,
                "comments": _connection([_wrap("PullRequestReviewComment", item, name) for item in comments], {}),
                "pullRequest": _wrap("PullRequest", pull, name) if pull else None,
            },
            name,
        )

    def actor(self, name, email, date):
        """A git actor, linked to the world's user whose login is the email's local part or the name."""
        users = known_users(self.run)
        login = next((key for key in (email.split("@")[0], name.lower()) if key in users), None)
        return {"name": name, "email": email, "date": date, "user": _wrap("User", users[login]) if login else None}

    def root(self, name, args):
        if name == "repository":
            return self.repository(f"{args['owner']}/{args['name']}")
        if name == "node":
            return self.node(args["id"])
        if name == "nodes":
            return [self.node(value) for value in args["ids"]]
        if name == "viewer":
            return _wrap("User", self.run.world.get("viewer", {"login": "eval-bot"}))
        if name in ("user", "organization", "repositoryOwner"):
            login = args["login"]
            users = [self.run.world.get("viewer", {})]
            users += [repo.get("repository", {}).get("owner", {}) for repo in self.run.repos.values()]
            user = next((obj for obj in users if obj.get("login") == login), None)
            if user is None:
                return self.missing(f"Could not resolve to a user or organization '{login}'.")
            return _wrap("Organization" if user.get("type") == "Organization" or name == "organization" else "User", user)
        if name == "search":
            return self.search(args)
        if name == "rateLimit":
            return {"limit": 5000, "remaining": 4999, "cost": 1, "used": 1, "resetAt": self.now}
        self.run.gaps.append(f"unsupported GraphQL query {name}")
        raise GraphQLError(f"Unsupported query: {name}", extensions={"type": "UNSUPPORTED"})

    @property
    def now(self):
        return self.run.world.get("now", "2026-01-02T03:04:05Z")

    def search(self, args):
        parsed = search.parse(args.get("query", ""), self.run.world.get("viewer", {}).get("login", ""))
        results = []
        if args.get("type") == "REPOSITORY":
            for repo_name, repo in self.run.repos.items():
                if parsed.repos and repo_name not in parsed.repos:
                    continue
                obj = repo.get("repository", {})
                text = " ".join(str(obj.get(key, "")) for key in ("name", "full_name", "description")).lower()
                if all(word in text for word in parsed.words):
                    results.append(_wrap("Repository", obj, repo_name))
        else:
            if parsed.unsupported:
                message = "Unsupported search qualifier: " + " ".join(parsed.unsupported)
                self.run.gaps.append(message)
                raise GraphQLError(message, extensions={"type": "UNSUPPORTED"})
            found = []
            for repo_name, repo in self.run.repos.items():
                for items, kind, typename in ((repo.get("issues", {}), "issue", "Issue"), (repo.get("pulls", {}), "pr", "PullRequest")):
                    found += [(obj, repo_name, typename) for obj in items.values() if search.matches(parsed, repo_name, kind, obj)]
            ordered = search.order(parsed, [obj for obj, _, _ in found])
            by_identity = {id(obj): (repo_name, typename) for obj, repo_name, typename in found}
            results = [_wrap(by_identity[id(obj)][1], obj, by_identity[id(obj)][0]) for obj in ordered]
        result = _connection(results, args)
        result.update(
            {
                "issueCount": sum(obj["__typename"] in ("Issue", "PullRequest") for obj in results),
                "repositoryCount": sum(obj["__typename"] == "Repository" for obj in results),
                "userCount": 0,
                "wikiCount": 0,
            }
        )
        return result

    def web_url(self, kind, obj):
        """The page URL of an object that the world seeded without html_url."""
        repo, base = obj.get("_repo"), self.run.base_url
        if not repo:
            return None
        if kind == "Repository":
            return f"{base}/{repo}"
        if kind == "PullRequest" and obj.get("number"):
            return f"{base}/{repo}/pull/{obj['number']}"
        if kind == "Issue" and obj.get("number"):
            return f"{base}/{repo}/issues/{obj['number']}"
        if kind == "Release" and obj.get("tag_name"):
            return f"{base}/{repo}/releases/tag/{obj['tag_name']}"
        if kind == "IssueComment" and obj.get("issue_number"):
            page = "pull" if str(obj["issue_number"]) in self.run.repo(repo).get("pulls", {}) else "issues"
            return f"{base}/{repo}/{page}/{obj['issue_number']}#issuecomment-{obj.get('id')}"
        if kind == "Milestone" and obj.get("number"):
            return f"{base}/{repo}/milestone/{obj['number']}"
        if kind == "PullRequestReview" and obj.get("pull_number"):
            return f"{base}/{repo}/pull/{obj['pull_number']}#pullrequestreview-{obj.get('id')}"
        if kind == "PullRequestReviewComment" and obj.get("pull_number"):
            return f"{base}/{repo}/pull/{obj['pull_number']}#discussion_r{obj.get('id')}"
        return None

    def rollup(self, name, sha):
        repo = self.run.repo(name)
        checks = [_wrap("CheckRun", entry, name) for entry in repo.get("check_runs", []) if entry.get("head_sha") == sha]
        latest = {item["context"]: item for item in repo.get("statuses", []) if item.get("sha") == sha}
        statuses = [
            _wrap(
                "StatusContext",
                {
                    "node_id": item["node_id"],
                    "context": item["context"],
                    "state": item["state"].upper(),
                    "description": item.get("description"),
                    "targetUrl": item.get("target_url"),
                    "createdAt": item.get("created_at"),
                },
                name,
            )
            for item in latest.values()
        ]
        if not checks and not statuses:
            return None
        failed = any(c.get("conclusion") in ("failure", "timed_out", "cancelled") for c in checks) or any(s["state"] in ("FAILURE", "ERROR") for s in statuses)
        state = "FAILURE" if failed else "SUCCESS"
        if any(c.get("status") != "completed" for c in checks) or any(s["state"] in ("PENDING", "EXPECTED") for s in statuses):
            state = "PENDING"
        return _wrap("StatusCheckRollup", {"node_id": f"Rollup_{sha}", "state": state, "_checks": [*checks, *statuses]}, name)

    def suite(self, name, checks):
        return _wrap(
            "CheckSuite",
            {
                "node_id": "Suite_" + str(checks[0].get("id", 0)) if checks else "Suite_0",
                "_checks": [_wrap("CheckRun", c.get("_source", c), name) for c in checks],
                "app": {"name": "GitHub Actions", "slug": "github-actions"},
            },
            name,
        )

    @staticmethod
    def state(obj, kind):
        if kind == "PullRequest" and (obj.get("merged") or obj.get("merged_at")):
            return "MERGED"
        return obj.get("state", "open").upper()
