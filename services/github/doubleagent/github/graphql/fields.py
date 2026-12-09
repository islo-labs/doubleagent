"""Resolving fields: ``resolve`` is the one resolver, ``related`` supplies connection-like fields."""

from __future__ import annotations

import re

from graphql import GraphQLError, GraphQLNonNull, get_named_type, is_enum_type, is_list_type, is_object_type

from doubleagent.github.graphql.support import _ABSENT, _REPOSITORY_FLAGS, _connection, _snake, _wrap
from doubleagent.github.rest.common import known_users
from doubleagent.github.rest.labels import repo_labels
from doubleagent.github.rest.milestones import _milestone_view
from doubleagent.github.rest.pulls import pull_files, pull_mergeability
from doubleagent.github.rest.releases import latest_release
from doubleagent.store import Gap


class Fields:
    """Resolving fields: ``resolve`` is the one resolver, ``related`` supplies connection-like fields."""

    def related(self, obj, field, args):
        kind = obj.get("__typename")
        name = obj.get("_repo")
        repo = self.run.repo(name) if name else {}
        number = obj.get("number")
        if field == "repository" and name:
            return self.repository(name)
        if kind == "Repository":
            if field in ("pullRequest", "issue"):
                return self.lookup(name, "PullRequest" if field == "pullRequest" else "Issue", args["number"])
            if field == "issueOrPullRequest":
                kind = "PullRequest" if str(args["number"]) in repo.get("pulls", {}) else "Issue"
                return self.lookup(name, kind, args["number"])
            if field in ("pullRequests", "issues"):
                obj_kind = "PullRequest" if field == "pullRequests" else "Issue"
                entries = list(repo.get("pulls" if field == "pullRequests" else "issues", {}).values())
                states = args.get("states")
                if states:
                    entries = [entry for entry in entries if self.state(entry, obj_kind) in states]
                filter_by = args.get("filterBy") or {}
                labels = args.get("labels") or filter_by.get("labels")
                if labels:
                    wanted = {label.lower() for label in labels}
                    entries = [entry for entry in entries if wanted <= {label["name"].lower() for label in entry.get("labels", [])}]
                if filter_by.get("assignee"):
                    entries = [entry for entry in entries if any(person.get("login") == filter_by["assignee"] for person in entry.get("assignees", []))]
                if filter_by.get("createdBy"):
                    entries = [entry for entry in entries if entry.get("user", {}).get("login") == filter_by["createdBy"]]
                if filter_by.get("mentioned"):
                    handle = "@" + filter_by["mentioned"].lower()
                    entries = [
                        entry
                        for entry in entries
                        if handle in (entry.get("body") or "").lower()
                        or any(handle in (item.get("body") or "").lower() for item in repo.get("comments", []) if item.get("issue_number") == entry.get("number"))
                    ]
                if filter_by.get("milestone"):
                    entries = [entry for entry in entries if filter_by["milestone"] in (str((entry.get("milestone") or {}).get("number")), (entry.get("milestone") or {}).get("title"))]
                if filter_by.get("since"):
                    entries = [entry for entry in entries if entry.get("updated_at", "") >= filter_by["since"]]
                unsupported = sorted(key for key in ("viewerSubscribed",) if filter_by.get(key))
                if unsupported:
                    message = f"Unsupported {field} filters: {', '.join(unsupported)}"
                    self.run.gaps.append(message)
                    raise GraphQLError(message, extensions={"type": "UNSUPPORTED"})
                if args.get("headRefName"):
                    entries = [entry for entry in entries if entry.get("head", {}).get("ref") == args["headRefName"]]
                if args.get("baseRefName"):
                    entries = [entry for entry in entries if entry.get("base", {}).get("ref") == args["baseRefName"]]
                order = args.get("orderBy") or {"field": "CREATED_AT", "direction": "DESC"}  # newest first, as GitHub lists them
                column = {"CREATED_AT": "created_at", "UPDATED_AT": "updated_at", "COMMENTS": "comments"}.get(order.get("field", "CREATED_AT"), "created_at")
                empty = 0 if column == "comments" else ""
                entries.sort(key=lambda entry: (entry.get(column) if isinstance(entry.get(column), type(empty)) else empty, entry.get("number", 0)), reverse=order.get("direction", "ASC") == "DESC")
                return _connection([_wrap(obj_kind, entry, name) for entry in entries], args)
            if field in ("defaultBranchRef", "ref"):
                ref = "refs/heads/" + obj.get("default_branch", "main") if field == "defaultBranchRef" else args["qualifiedName"]
                if not ref.startswith("refs/"):
                    ref = "refs/heads/" + ref
                try:
                    sha = self.run.git(name, "rev-parse", "--verify", ref).decode().strip()
                except Gap:
                    if field == "defaultBranchRef":
                        return None
                    return self.missing(f"Could not resolve to ref '{ref}' in {name}.")
                prefix = "refs/tags/" if ref.startswith("refs/tags/") else "refs/heads/"
                return _wrap("Ref", {"name": ref.removeprefix(prefix), "prefix": prefix, "target": self.ref_target(name, sha)}, name)
            if field == "refs":
                prefix = args.get("refPrefix") or "refs/heads/"
                try:
                    raw = self.run.git(name, "for-each-ref", "--format=%(refname)\t%(objectname)", prefix).decode()
                except Gap:
                    return self.missing(f"No git refs in world {self.run.world_id}.")
                found = [line.split("\t") for line in raw.splitlines() if line]
                query = (args.get("query") or "").lower()
                refs = [{"name": ref.removeprefix(prefix), "prefix": prefix, "target": self.ref_target(name, sha)} for ref, sha in found if query in ref.removeprefix(prefix).lower()]
                return _connection([_wrap("Ref", item, name) for item in refs], args)
            if field == "object":
                expression = args.get("expression") or args.get("oid")
                if expression is None:
                    return None
                if ":" in expression:
                    try:
                        text = self.run.git(name, "show", "--end-of-options", expression).decode()
                    except Gap:
                        return self.missing(f"Could not resolve to object '{expression}' in {name}.")
                    return _wrap("Blob", {"text": text, "isBinary": False, "byteSize": len(text.encode())}, name)
                return self.commit(name, expression)
            if field == "owner":
                return _wrap("Organization" if obj.get("owner", {}).get("type") == "Organization" else "User", obj.get("owner", {"login": name.split("/")[0]}))
            if field in ("assignableUsers", "mentionableUsers"):
                return _connection([_wrap("User", user, name) for user in known_users(self.run).values()], args)
            if field in ("labels", "label"):
                labels = repo_labels(repo)
                if field == "label":
                    found = next((item for item in labels if item["name"].lower() == args["name"].lower()), None)
                    return _wrap("Label", found, name)
                if args.get("query"):
                    labels = [item for item in labels if args["query"].lower() in item["name"].lower()]
                return _connection([_wrap("Label", item, name) for item in labels], args)
            if field in ("releases", "latestRelease", "release"):
                releases = list(reversed(repo.get("releases", [])))
                if field == "release":
                    return _wrap("Release", next((item for item in releases if item.get("tag_name") == args["tagName"]), None), name)
                if field == "latestRelease":
                    return _wrap("Release", latest_release(repo.get("releases", [])), name)
                return _connection([_wrap("Release", item, name) for item in releases], args)
            if field in ("milestones", "milestone"):
                milestones = [_milestone_view(repo, item) for item in repo.get("milestones", [])]
                if field == "milestone":
                    return _wrap("Milestone", next((item for item in milestones if item["number"] == args["number"]), None), name)
                states = args.get("states")
                if states:
                    milestones = [item for item in milestones if item.get("state", "open").upper() in states]
                return _connection([_wrap("Milestone", item, name) for item in milestones], args)
        if kind in ("Milestone", "Label") and field in ("issues", "pullRequests"):
            wanted = obj.get("number") if kind == "Milestone" else str(obj.get("name", "")).lower()
            entries = [
                entry
                for entry in repo.get("issues" if field == "issues" else "pulls", {}).values()
                if (entry.get("milestone") or {}).get("number") == wanted or kind == "Label" and wanted in {label["name"].lower() for label in entry.get("labels", [])}
            ]
            states = args.get("states")
            obj_kind = "Issue" if field == "issues" else "PullRequest"
            if states:
                entries = [entry for entry in entries if self.state(entry, obj_kind) in states]
            return _connection([_wrap(obj_kind, entry, name) for entry in entries], args)
        if kind == "Ref" and field == "compare":
            return self.compare(name, obj, args["headRef"])
        if kind == "Repository" and field == "repositoryTopics":
            return _connection(
                [
                    {"__typename": "RepositoryTopic", "id": f"RT_{topic}", "url": f"{self.run.base_url}/topics/{topic}", "topic": {"__typename": "Topic", "id": f"T_{topic}", "name": topic}}
                    for topic in obj.get("topics", [])
                ],
                args,
            )
        if kind in ("PullRequest", "Issue"):
            if field in ("labels", "assignees", "participants"):
                target = "Label" if field == "labels" else "User"
                return _connection([_wrap(target, entry, name) for entry in obj.get(field, [])], args)
            if field == "comments":
                entries = [entry for entry in repo.get("comments", []) if entry.get("issue_number") == number]
                return _connection([_wrap("IssueComment", entry, name) for entry in entries], args)
            if field in ("reviews", "latestReviews", "latestOpinionatedReviews"):
                entries = [entry for entry in repo.get("reviews", []) if entry.get("pull_number") == number]
                if field != "reviews":  # the latest review of each author; "opinionated" ones approve, request changes or were dismissed
                    latest = {}
                    for entry in entries:
                        if str(entry.get("state", "")).upper() != "PENDING":
                            latest[entry.get("user", {}).get("login")] = entry
                    entries = [entry for entry in latest.values() if field == "latestReviews" or str(entry.get("state", "")).upper() in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")]
                return _connection([_wrap("PullRequestReview", entry, name) for entry in entries], args)
            if field == "reviewThreads":
                entries = [entry for entry in repo.get("review_comments", []) if entry.get("pull_number") == number]
                return _connection([self.thread(name, entry) for entry in entries if not entry.get("in_reply_to_id")], args)
            if field == "commits":
                head, base = obj.get("head", {}).get("sha"), obj.get("base", {}).get("sha")
                if not head:
                    return _connection([], args)
                try:
                    shas = self.run.git(name, "rev-list", "--reverse", f"{base}..{head}" if base else head).decode().splitlines()
                except Gap:
                    shas = [head]
                return _connection([_wrap("PullRequestCommit", {"commit": self.commit(name, sha), "node_id": f"PRCommit_{number}_{sha}"}, name) for sha in shas], args)
            if field in ("headRepository", "baseRepository"):
                return self.repository(obj.get("head" if field == "headRepository" else "base", {}).get("repo", {}).get("full_name", name))
            if field in ("headRef", "baseRef"):
                ref = obj.get("head" if field == "headRef" else "base", {})
                return _wrap("Ref", {"name": ref.get("ref", ""), "target": self.commit(name, ref["sha"]) if ref.get("sha") else None}, name)
            if field == "statusCheckRollup":
                return self.rollup(name, obj.get("head", {}).get("sha"))
            if field == "files" or kind == "PullRequest" and repo.get("git") and field in ("changedFiles", "additions", "deletions"):
                try:
                    files = pull_files(self.run, repo, name, obj)
                except Gap:
                    return self.missing(f"Pull request files are not in world {self.run.world_id}.")
                if field == "changedFiles":
                    return len(files)
                if field in ("additions", "deletions"):
                    return sum(file[field] for file in files)
                return _connection(
                    [
                        _wrap(
                            "PullRequestChangedFile",
                            {
                                **entry,
                                "path": entry.get("filename", ""),
                                "changeType": {"added": "ADDED", "removed": "DELETED", "modified": "MODIFIED", "renamed": "RENAMED"}.get(entry.get("status"), "MODIFIED"),
                            },
                            name,
                        )
                        for entry in files
                    ],
                    args,
                )
            if kind == "PullRequest" and field in ("mergeCommit", "mergedBy"):
                if not obj.get("merge_commit_sha" if field == "mergeCommit" else "merged_by"):
                    return None
                if field == "mergedBy":
                    return _wrap("User", obj["merged_by"])
                sha = obj["merge_commit_sha"]
                return self.commit(name, sha) if repo.get("git") else _wrap("Commit", {"oid": sha, "node_id": f"Commit:{name}:{sha}", "message": ""}, name)
            if field == "closingIssuesReferences" and kind == "PullRequest":
                keyword = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:[\w.-]+/[\w.-]+)?#(\d+)"
                numbers = dict.fromkeys(re.findall(keyword, obj.get("body") or "", re.IGNORECASE))
                issues = [repo["issues"][number] for number in numbers if number in repo.get("issues", {})]
                return _connection([_wrap("Issue", issue, name) for issue in issues], args)
            if field == "reviewRequests" and kind == "PullRequest":
                return _connection(
                    [{"__typename": "ReviewRequest", "id": f"RR_{number}_{person['login']}", "requestedReviewer": _wrap("User", person, name)} for person in obj.get("requested_reviewers", [])], args
                )
            if field == "reviewDecision" and kind == "PullRequest":
                latest = {}
                for review in repo.get("reviews", []):
                    if review.get("pull_number") == number and str(review.get("state", "")).upper() in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                        latest[review.get("user", {}).get("login")] = review["state"].upper()
                if "CHANGES_REQUESTED" in latest.values():
                    return "CHANGES_REQUESTED"
                return "APPROVED" if "APPROVED" in latest.values() else None
        if kind == "Commit":
            sha = obj.get("oid")
            if field == "statusCheckRollup":
                return self.rollup(name, sha)
            if field == "checkSuites":
                checks = [entry for entry in repo.get("check_runs", []) if entry.get("head_sha") == sha]
                suite = self.suite(name, checks)
                return _connection([suite] if checks else [], args)
        if kind == "StatusCheckRollup" and field == "contexts":
            return _connection(obj.get("_checks", []), args)
        if kind == "CheckRun" and field == "checkSuite":
            return self.suite(name, [obj])
        if kind == "CheckSuite":
            if field == "checkRuns":
                return _connection(obj.get("_checks", []), args)
            if field == "workflowRun":
                runs = repo.get("workflow_runs", [])
                return _wrap("WorkflowRun", runs[0], name) if runs else None
        if kind == "WorkflowRun" and field == "workflow":
            return _wrap("Workflow", {"name": obj.get("name", "workflow"), "path": obj.get("path", ".github/workflows/ci.yml")}, name)
        if kind in ("PullRequestReview", "PullRequestReviewComment") and field in ("commit", "originalCommit"):
            sha = obj.get("commit_id") if field == "commit" else obj.get("original_commit_id", obj.get("commit_id"))
            if not sha:
                return None
            return self.commit(name, sha) if repo.get("git") else _wrap("Commit", {"oid": sha, "node_id": f"Commit:{name}:{sha}", "message": ""}, name)
        if kind in ("IssueComment", "PullRequestReview", "PullRequestReviewComment"):
            if field == "pullRequest":
                num = obj.get("pull_number", obj.get("issue_number"))
                return self.lookup(name, "PullRequest", num) if str(num) in repo.get("pulls", {}) else None
            if field == "issue":
                num = obj.get("issue_number", obj.get("pull_number"))
                return _wrap("Issue", repo.get("issues", {}).get(str(num), repo.get("pulls", {}).get(str(num), {})), name)
        return _ABSENT

    def resolve(self, obj, info, **args):
        field, parent = info.field_name, info.parent_type.name
        if parent == "Query":
            return self.root(field, args)
        if parent == "Mutation":
            return self.mutate(field, args.get("input", {}))
        obj = obj or {}
        related = self.related(obj, field, args)
        if related is not _ABSENT:
            return related
        kind = obj.get("__typename", parent)
        if field == "id" and obj.get("node_id") is not None:
            return obj["node_id"]
        if field == "id" and kind in ("User", "Organization", "Bot") and obj.get("id") is not None:
            return f"U_{obj['id']}"
        if field == "autoMergeRequest" and kind == "PullRequest":
            auto = obj.get("auto_merge")
            return (
                {
                    "__typename": "AutoMergeRequest",
                    "enabledAt": auto["enabled_at"],
                    "mergeMethod": auto["merge_method"].upper(),
                    "enabledBy": _wrap("User", auto["enabled_by"]),
                    "commitHeadline": None,
                    "commitBody": None,
                }
                if auto
                else None
            )
        if field == "milestone" and kind in ("PullRequest", "Issue"):
            return _wrap("Milestone", obj["milestone"], obj.get("_repo")) if obj.get("milestone") else None
        if field in ("locked", "activeLockReason") and kind in ("PullRequest", "Issue"):
            return bool(obj.get("locked")) if field == "locked" else (obj.get("active_lock_reason") or "").upper().replace("-", "_") or None
        if field == "fullDatabaseId" and "id" in obj:
            return str(obj["id"])
        if field == "databaseId" and "id" in obj:
            return obj["id"]
        if field == "id" and "id" in obj:
            return str(obj["id"])
        if field == "author" and "user" in obj:
            return _wrap("Bot" if obj["user"].get("type") == "Bot" else "User", obj["user"])
        if field == "state" and kind in ("PullRequest", "Issue"):
            return self.state(obj, kind)
        if field == "state" and kind == "Milestone":
            return obj.get("state", "open").upper()
        if field in ("openIssueCount", "closedIssueCount") and kind == "Milestone":
            return obj.get("open_issues" if field == "openIssueCount" else "closed_issues", 0)
        if field == "dueOn" and kind == "Milestone":
            return obj.get("due_on")
        if field in ("status", "conclusion") and kind in ("CheckRun", "CheckSuite"):
            value = obj.get(_snake(field))
            if value:
                return value.upper()
        if field == "state" and kind == "PullRequestReview":
            return obj.get("state", "COMMENTED").upper()
        if field == "url":
            return obj.get("html_url") or self.web_url(kind, obj) or obj.get("url") or self.run.base_url
        if kind == "Repository" and field == "visibility":
            return "PRIVATE" if obj.get("private") else "PUBLIC"
        if kind == "Repository" and field == "pushedAt":
            return obj.get("pushed_at") or obj.get("updated_at")
        if kind == "Repository" and field in _REPOSITORY_FLAGS:
            key, default = _REPOSITORY_FLAGS[field]
            return obj.get(key, default)
        if field == "stateReason" and kind == "Issue":
            reason = obj.get("state_reason") or ("completed" if obj.get("state") == "closed" else None)
            return reason.upper() if reason else None
        if field == "viewerDidAuthor":
            return obj.get("user", {}).get("login") == self.run.world.get("viewer", {}).get("login")
        if kind == "Release":
            if field == "isLatest":
                newest = latest_release(self.run.repo(obj["_repo"]).get("releases", [])) if obj.get("_repo") else None
                return bool(newest) and newest.get("id") == obj.get("id")
            if field == "author":
                return _wrap("User", obj["author"]) if obj.get("author") else None
            if field in ("isDraft", "isPrerelease", "description"):
                return {"isDraft": obj.get("draft", False), "isPrerelease": obj.get("prerelease", False), "description": obj.get("body")}[field]
        if field == "nameWithOwner" and kind == "Repository":
            return obj.get("full_name", obj.get("_repo", ""))
        if field == "isPrivate":
            return obj.get("private", False)
        if field == "isFork":
            return obj.get("fork", False)
        if field == "isDraft":
            return obj.get("draft", False)
        if field in ("headRefName", "baseRefName", "headRefOid", "baseRefOid"):
            side = obj.get("head" if field.startswith("head") else "base", {})
            return side.get("ref" if field.endswith("Name") else "sha", "")
        if field == "headRepositoryOwner":
            owner = obj.get("head", {}).get("repo", {}).get("owner")
            if not owner and obj.get("_repo"):
                owner = self.run.repo(obj["_repo"]).get("repository", {}).get("owner", {})
            owner = owner or {"login": obj.get("_repo", "/").split("/")[0]}
            return _wrap("Organization" if owner.get("type") == "Organization" else "User", owner)
        if field in ("bodyText", "bodyHTML"):
            return obj.get("body", "") or ""
        if field in ("messageHeadline", "messageHeadlineHTML"):
            return obj.get("message", "").split("\n", 1)[0]
        if field in ("messageBody", "messageBodyHTML"):
            return obj.get("message", "").partition("\n")[2].strip()
        if field == "abbreviatedOid":
            return obj.get("oid", "")[:7]
        if field == "merged":
            return bool(obj.get("merged", obj.get("merged_at")))
        if field == "closed":
            return obj.get("state") == "closed"
        if field in ("mergeable", "mergeStateStatus"):
            source = obj.get("_source", obj)
            if obj.get("_repo") and "head" in source:
                mergeable, state = pull_mergeability(self.run, obj["_repo"], self.run.repo(obj["_repo"]), source)
            else:
                mergeable, state = obj.get("mergeable", True), "clean"
            if field == "mergeable":
                return "MERGEABLE" if mergeable else "CONFLICTING"
            return state.upper() if state in ("clean", "dirty", "draft", "unstable", "behind", "blocked") else "CLEAN"
        if field in (
            "viewerCanUpdate",
            "viewerCanDelete",
            "viewerCanReact",
            "viewerCanSubscribe",
            "viewerCanReply",
            "viewerCanResolve",
            "viewerCanReopen",
            "viewerCanClose",
            "viewerCanMergeAsAdmin",
            "viewerCanEnableAutoMerge",
        ):
            return True
        if field == "viewerPermission":
            return "ADMIN"
        if field == "authorAssociation":
            return obj.get("author_association", "CONTRIBUTOR")
        if field == "reviewDecision":
            return None
        if field == "reactionGroups":
            return []
        if field in obj:
            return obj[field]
        snake = _snake(field)
        if snake in obj and obj[snake] is not None:
            return obj[snake]
        # Non-null display fields need valid values even when a sparse world omits them.
        return self.default(info.return_type, field, obj)

    def default(self, typ, field, obj):
        if isinstance(typ, GraphQLNonNull):
            typ = typ.of_type
        else:
            return None
        if is_list_type(typ):
            return []
        named = get_named_type(typ)
        if is_enum_type(named):
            return next(iter(named.values))
        if is_object_type(named):
            if named.name.endswith("Connection"):
                return _connection([], {})
            return {"__typename": named.name, "_repo": obj.get("_repo")}
        if named.name == "Boolean":
            return False
        if named.name in ("Int", "Float", "BigInt"):
            return 0
        if named.name in ("DateTime", "GitTimestamp", "Date"):
            return self.now
        if named.name == "URI":
            return self.run.base_url
        if named.name == "GitObjectID":
            return "0" * 40
        return ""

    def issue_changes(self, repo_name, args):
        """REST issue fields for the assignee, label, project and milestone inputs of an update."""
        changes = {}
        if args.get("projectIds"):
            message = "Unsupported input: projectIds"
            self.run.gaps.append(message)
            raise GraphQLError(message, extensions={"type": "UNSUPPORTED"})
        if args.get("assigneeIds") is not None:
            changes["assignees"] = self.logins(args["assigneeIds"])
        if args.get("labelIds") is not None:
            changes["labels"] = self.label_names(repo_name, args["labelIds"])
        if "milestoneId" in args:
            if args["milestoneId"] is None:
                changes["milestone"] = None
            else:
                milestone = self.node(args["milestoneId"])
                if milestone["__typename"] != "Milestone":
                    raise GraphQLError("The milestoneId must refer to a milestone", extensions={"type": "UNPROCESSABLE"})
                changes["milestone"] = milestone["number"]
        return changes
