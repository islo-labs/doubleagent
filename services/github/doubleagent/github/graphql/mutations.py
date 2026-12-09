"""Mutations: whitelisted inputs, each one performed through the REST handlers."""

from __future__ import annotations

import copy

from graphql import GraphQLError

from doubleagent.github.graphql.support import _cursor, _wrap
from doubleagent.github.rest import serve as rest_serve
from doubleagent.github.rest.common import known_users
from doubleagent.github.rest.labels import repo_labels
from doubleagent.github.rest.pulls import pull_mergeability
from doubleagent.store import BadRequest, Gap


class Mutations:
    """Mutations: whitelisted inputs, each one performed through the REST handlers."""

    def rest(self, method, repo, suffix, body):
        try:
            return rest_serve(self.run, method, f"/repos/{repo}{suffix}", {}, body, {})
        except BadRequest as error:
            raise GraphQLError(str(error), extensions={"type": "UNPROCESSABLE"}) from None
        except Gap as error:
            return self.missing(str(error))

    def mutate(self, name, args):
        fields = {
            "addComment": {"subjectId", "body"},
            "createPullRequest": {"repositoryId", "headRefName", "baseRefName", "title", "body", "draft", "maintainerCanModify"},
            "closePullRequest": {"pullRequestId"},
            "reopenPullRequest": {"pullRequestId"},
            "mergePullRequest": {"pullRequestId", "commitHeadline", "commitBody", "mergeMethod", "expectedHeadOid", "authorEmail"},
            "updatePullRequest": {"pullRequestId", "title", "body", "state", "baseRefName", "maintainerCanModify", "assigneeIds", "labelIds", "projectIds", "milestoneId"},
            "updateIssueComment": {"id", "body"},
            "deleteIssueComment": {"id"},
            "resolveReviewThread": {"threadId"},
            "unresolveReviewThread": {"threadId"},
            "enablePullRequestAutoMerge": {"pullRequestId", "mergeMethod", "commitHeadline", "commitBody", "authorEmail", "expectedHeadOid", "includeStack"},
            "disablePullRequestAutoMerge": {"pullRequestId", "includeStack"},
            "lockLockable": {"lockableId", "lockReason"},
            "unlockLockable": {"lockableId"},
            "addPullRequestReview": {"pullRequestId", "body", "event", "commitOID"},
            "createIssue": {"repositoryId", "title", "body", "labelIds", "assigneeIds", "projectIds", "milestoneId"},
            "addAssigneesToAssignable": {"assignableId", "assigneeIds"},
            "removeAssigneesFromAssignable": {"assignableId", "assigneeIds"},
            "requestReviews": {"pullRequestId", "userIds", "teamIds", "union"},
            "updateIssue": {"id", "title", "body", "state", "assigneeIds", "labelIds", "projectIds", "milestoneId"},
            "submitPullRequestReview": {"pullRequestId", "pullRequestReviewId", "event", "body"},
            "dismissPullRequestReview": {"pullRequestReviewId", "message"},
            "deletePullRequestReview": {"pullRequestReviewId"},
            "addPullRequestReviewThreadReply": {"pullRequestId", "pullRequestReviewId", "pullRequestReviewThreadId", "body"},
            "markPullRequestReadyForReview": {"pullRequestId"},
            "convertPullRequestToDraft": {"pullRequestId"},
            "updatePullRequestBranch": {"pullRequestId", "expectedHeadOid", "updateMethod"},
            "closeIssue": {"issueId", "stateReason"},
            "reopenIssue": {"issueId"},
            "addLabelsToLabelable": {"labelableId", "labelIds"},
            "removeLabelsFromLabelable": {"labelableId", "labelIds"},
        }
        unsupported = set(args) - fields.get(name, set()) - {"clientMutationId"}
        if name in fields and unsupported:
            message = f"Unsupported {name} inputs: {', '.join(sorted(unsupported))}"
            self.run.gaps.append(message)
            raise GraphQLError(message, extensions={"type": "UNSUPPORTED"})
        if name == "addComment":
            subject = self.node(args["subjectId"])
            if subject["__typename"] not in ("PullRequest", "Issue"):
                raise GraphQLError("Comments require an issue or pull request", extensions={"type": "UNPROCESSABLE"})
            if not args.get("body", "").strip():
                raise GraphQLError("Body cannot be blank", extensions={"type": "UNPROCESSABLE"})
            repo_name = subject["_repo"]
            reply = self.rest("POST", repo_name, f"/issues/{subject['number']}/comments", {"body": args["body"]})
            comment_id = reply.data["id"]
            comment = next(entry for entry in self.run.repo(repo_name)["comments"] if entry["id"] == comment_id)
            wrapped = _wrap("IssueComment", comment, repo_name)
            self.run.effect = {"comment": copy.deepcopy(comment)}
            return {"subject": subject, "commentEdge": {"node": wrapped, "cursor": _cursor(comment_id)}, "clientMutationId": args.get("clientMutationId")}
        if name == "createPullRequest":
            repository = self.node(args["repositoryId"])
            if repository["__typename"] != "Repository":
                raise GraphQLError("repositoryId must refer to a repository")
            repo_name = repository["_repo"]
            repo = self.run.repo(repo_name)
            if not args.get("title", "").strip():
                raise GraphQLError("Title cannot be blank")
            reply = self.rest(
                "POST", repo_name, "/pulls", {"head": args["headRefName"], "base": args["baseRefName"], "title": args["title"], "body": args.get("body", ""), "draft": args.get("draft", False)}
            )
            pull = repo["pulls"][str(reply.data["number"])]
            pull["maintainer_can_modify"] = args.get("maintainerCanModify", True)
            return {"pullRequest": _wrap("PullRequest", pull, repo_name), "clientMutationId": args.get("clientMutationId")}
        pr_mutations = {
            "closePullRequest",
            "reopenPullRequest",
            "mergePullRequest",
            "updatePullRequest",
            "addPullRequestReview",
            "markPullRequestReadyForReview",
            "convertPullRequestToDraft",
            "updatePullRequestBranch",
            "enablePullRequestAutoMerge",
            "disablePullRequestAutoMerge",
        }
        if name in pr_mutations:
            pull = self.node(args["pullRequestId"])
            if pull["__typename"] != "PullRequest":
                raise GraphQLError("pullRequestId must refer to a pull request")
            source = pull["_source"]
            repo_name = pull["_repo"]
            if name in ("closePullRequest", "reopenPullRequest"):
                self.rest("PATCH", repo_name, f"/pulls/{pull['number']}", {"state": "closed" if name == "closePullRequest" else "open"})
            elif name == "mergePullRequest":
                self.rest("PUT", repo_name, f"/pulls/{pull['number']}/merge", {"sha": args.get("expectedHeadOid"), "merge_method": args.get("mergeMethod", "MERGE").lower()})
            elif name in ("markPullRequestReadyForReview", "convertPullRequestToDraft"):
                if source.get("state") != "open":
                    raise GraphQLError("Pull request is not open", extensions={"type": "UNPROCESSABLE"})
                source["draft"] = name == "convertPullRequestToDraft"
                source["updated_at"] = self.now
            elif name == "updatePullRequestBranch":
                if args.get("updateMethod") == "REBASE":
                    message = "Unsupported updatePullRequestBranch updateMethod: REBASE"
                    self.run.gaps.append(message)
                    raise GraphQLError(message, extensions={"type": "UNSUPPORTED"})
                self.rest("PUT", repo_name, f"/pulls/{pull['number']}/update-branch", {"expected_head_sha": args["expectedHeadOid"]} if args.get("expectedHeadOid") else {})
            elif name == "updatePullRequest":
                mapping = {"title": "title", "body": "body", "state": "state", "baseRefName": "base", "maintainerCanModify": "maintainer_can_modify"}
                changes = {target: args[key] for key, target in mapping.items() if key in args}
                if "state" in changes:
                    changes["state"] = changes["state"].lower()
                if changes:
                    self.rest("PATCH", repo_name, f"/pulls/{pull['number']}", changes)
                extras = self.issue_changes(repo_name, args)
                if extras:
                    self.rest("PATCH", repo_name, f"/issues/{pull['number']}", extras)
            elif name == "enablePullRequestAutoMerge":
                if source.get("state") != "open":
                    raise GraphQLError("Pull request is not open", extensions={"type": "UNPROCESSABLE"})
                if pull_mergeability(self.run, repo_name, self.run.repo(repo_name), source)[1] == "clean":
                    raise GraphQLError("Pull request is in clean status", extensions={"type": "UNPROCESSABLE"})
                source["auto_merge"] = {
                    "enabled_by": self.run.world.get("viewer", {"login": "eval-bot"}),
                    "enabled_at": self.now,
                    "merge_method": (args.get("mergeMethod") or "MERGE").lower(),
                    "commit_title": args.get("commitHeadline"),
                    "commit_message": args.get("commitBody"),
                }
            elif name == "disablePullRequestAutoMerge":
                source["auto_merge"] = None
            else:
                body = {"body": args.get("body", ""), "event": args.get("event", "PENDING")}
                if args.get("commitOID"):
                    body["commit_id"] = args["commitOID"]
                reply = self.rest("POST", repo_name, f"/pulls/{pull['number']}/reviews", body)
                review = next(entry for entry in self.run.repo(repo_name)["reviews"] if entry["id"] == reply.data["id"])
                self.run.effect = {"review": copy.deepcopy(review)}
                return {"pullRequestReview": _wrap("PullRequestReview", review, repo_name), "clientMutationId": args.get("clientMutationId")}
            self.run.effect = {"pull_request": copy.deepcopy(source)}
            return {"pullRequest": _wrap("PullRequest", source, repo_name), "clientMutationId": args.get("clientMutationId")}
        client_id = args.get("clientMutationId")
        if name == "createIssue":
            repository = self.node(args["repositoryId"])
            if repository["__typename"] != "Repository":
                raise GraphQLError("repositoryId must refer to a repository")
            repo_name = repository["_repo"]
            names = self.label_names(repo_name, args.get("labelIds") or [])
            extras = self.issue_changes(repo_name, {key: value for key, value in args.items() if key in ("milestoneId", "projectIds")})
            reply = self.rest(
                "POST", repo_name, "/issues", {"title": args.get("title", ""), "body": args.get("body", ""), "labels": names, "assignees": self.logins(args.get("assigneeIds") or []), **extras}
            )
            issue = self.run.repo(repo_name)["issues"][str(reply.data["number"])]
            return {"issue": _wrap("Issue", issue, repo_name), "clientMutationId": client_id}
        if name in ("updateIssue", "closeIssue", "reopenIssue"):
            issue = self.node(args["id"] if name == "updateIssue" else args["issueId"])
            if issue["__typename"] != "Issue":
                raise GraphQLError("The id must refer to an issue")
            changes = {}
            if name == "closeIssue":
                changes = {"state": "closed", "state_reason": (args.get("stateReason") or "COMPLETED").lower()}
            elif name == "reopenIssue":
                changes = {"state": "open"}
            else:
                changes = {key: args[key] for key in ("title", "body") if key in args}
                if "state" in args:
                    changes["state"] = args["state"].lower()
                changes.update(self.issue_changes(issue["_repo"], args))
            self.rest("PATCH", issue["_repo"], f"/issues/{issue['number']}", changes)
            return {"issue": _wrap("Issue", issue["_source"], issue["_repo"]), "clientMutationId": client_id}
        if name in ("addLabelsToLabelable", "removeLabelsFromLabelable"):
            subject = self.node(args["labelableId"])
            if subject["__typename"] not in ("Issue", "PullRequest"):
                raise GraphQLError("Labels require an issue or pull request", extensions={"type": "UNPROCESSABLE"})
            names = self.label_names(subject["_repo"], args.get("labelIds", []))
            base = f"/issues/{subject['number']}/labels"
            if name == "addLabelsToLabelable":
                self.rest("POST", subject["_repo"], base, {"labels": names})
            else:
                present = {item["name"].lower() for item in subject["_source"].get("labels", [])}
                for label in names:
                    if label.lower() in present:  # removing a label the issue does not carry is not an error
                        self.rest("DELETE", subject["_repo"], f"{base}/{label}", None)
            return {"labelable": _wrap(subject["__typename"], subject["_source"], subject["_repo"]), "clientMutationId": client_id}
        if name in ("addAssigneesToAssignable", "removeAssigneesFromAssignable"):
            subject = self.node(args["assignableId"])
            if subject["__typename"] not in ("Issue", "PullRequest"):
                raise GraphQLError("Assignees require an issue or pull request", extensions={"type": "UNPROCESSABLE"})
            self.rest("POST" if name.startswith("add") else "DELETE", subject["_repo"], f"/issues/{subject['number']}/assignees", {"assignees": self.logins(args.get("assigneeIds") or [])})
            return {"assignable": _wrap(subject["__typename"], subject["_source"], subject["_repo"]), "clientMutationId": client_id}
        if name in ("submitPullRequestReview", "dismissPullRequestReview", "deletePullRequestReview"):
            review = self.node(args["pullRequestReviewId"])
            if review["__typename"] != "PullRequestReview":
                raise GraphQLError("The pullRequestReviewId must refer to a review", extensions={"type": "UNPROCESSABLE"})
            repo_name, base = review["_repo"], f"/pulls/{review['pull_number']}/reviews/{review['id']}"
            if name == "submitPullRequestReview":
                body = {"event": args["event"]}
                if "body" in args:
                    body["body"] = args["body"]
                self.rest("POST", repo_name, base + "/events", body)
            elif name == "dismissPullRequestReview":
                self.rest("PUT", repo_name, base + "/dismissals", {"message": args["message"]})
            else:
                self.rest("DELETE", repo_name, base, None)
            return {"pullRequestReview": _wrap("PullRequestReview", review["_source"], repo_name), "clientMutationId": client_id}
        if name == "addPullRequestReviewThreadReply":
            thread = self.node(args["pullRequestReviewThreadId"])
            if thread["__typename"] != "PullRequestReviewThread":
                raise GraphQLError("The pullRequestReviewThreadId must refer to a review thread", extensions={"type": "UNPROCESSABLE"})
            reply = self.rest("POST", thread["_repo"], f"/pulls/{thread['pull_number']}/comments/{thread['id']}/replies", {"body": args["body"]})
            created = next(item for item in self.run.repo(thread["_repo"])["review_comments"] if item["id"] == reply.data["id"])
            return {"comment": _wrap("PullRequestReviewComment", created, thread["_repo"]), "clientMutationId": client_id}
        if name in ("updateIssueComment", "deleteIssueComment"):
            comment = self.node(args["id"])
            if comment["__typename"] != "IssueComment":
                raise GraphQLError("The id must refer to an issue comment", extensions={"type": "UNPROCESSABLE"})
            if name == "deleteIssueComment":
                self.rest("DELETE", comment["_repo"], f"/issues/comments/{comment['id']}", None)
                return {"clientMutationId": client_id}
            if not args.get("body", "").strip():
                raise GraphQLError("Body cannot be blank", extensions={"type": "UNPROCESSABLE"})
            self.rest("PATCH", comment["_repo"], f"/issues/comments/{comment['id']}", {"body": args["body"]})
            return {"issueComment": _wrap("IssueComment", comment["_source"], comment["_repo"]), "clientMutationId": client_id}
        if name in ("resolveReviewThread", "unresolveReviewThread"):
            thread = self.node(args["threadId"])
            if thread["__typename"] != "PullRequestReviewThread":
                raise GraphQLError("The threadId must refer to a review thread", extensions={"type": "UNPROCESSABLE"})
            parent = next(item for item in self.run.repo(thread["_repo"])["review_comments"] if item["id"] == thread["id"])
            resolved = name == "resolveReviewThread"
            parent["thread_resolved"] = resolved
            parent["resolved_by"] = self.run.world.get("viewer", {"login": "eval-bot"}) if resolved else None
            self.run.effect = {"review_comment": copy.deepcopy(parent)}
            return {"thread": self.thread(thread["_repo"], parent), "clientMutationId": client_id}
        if name in ("lockLockable", "unlockLockable"):
            subject = self.node(args["lockableId"])
            if subject["__typename"] not in ("Issue", "PullRequest"):
                raise GraphQLError("Only issues and pull requests can be locked", extensions={"type": "UNPROCESSABLE"})
            reason = (args.get("lockReason") or "").lower().replace("_", "-")
            self.rest("PUT" if name == "lockLockable" else "DELETE", subject["_repo"], f"/issues/{subject['number']}/lock", {"lock_reason": reason} if reason else {})
            record = _wrap(subject["__typename"], subject["_source"], subject["_repo"])
            return {"lockedRecord": record, "unlockedRecord": record, "clientMutationId": client_id}
        if name == "requestReviews":
            pull = self.node(args["pullRequestId"])
            if pull["__typename"] != "PullRequest":
                raise GraphQLError("pullRequestId must refer to a pull request")
            if args.get("teamIds"):
                message = "Unsupported requestReviews input: teamIds"
                self.run.gaps.append(message)
                raise GraphQLError(message, extensions={"type": "UNSUPPORTED"})
            base = f"/pulls/{pull['number']}/requested_reviewers"
            if args.get("union") is False:
                current = [person["login"] for person in pull["_source"].get("requested_reviewers", [])]
                if current:
                    self.rest("DELETE", pull["_repo"], base, {"reviewers": current})
            self.rest("POST", pull["_repo"], base, {"reviewers": self.logins(args.get("userIds") or [])})
            return {"pullRequest": _wrap("PullRequest", pull["_source"], pull["_repo"]), "clientMutationId": client_id}
        self.run.gaps.append(f"unsupported GraphQL mutation {name}")
        raise GraphQLError(f"Unsupported mutation: {name}", extensions={"type": "UNSUPPORTED"})

    def logins(self, ids):
        users = list(known_users(self.run).values())
        logins = []
        for ident in ids:
            user = next((item for item in users if ident in (str(item.get("node_id")), f"U_{item.get('id')}", str(item.get("id")))), None)
            if user is None:
                raise GraphQLError(f"Could not resolve to a User with the global id of '{ident}'.", extensions={"type": "NOT_FOUND"})
            logins.append(user["login"])
        return logins

    def label_names(self, repo_name, ids):
        labels = repo_labels(self.run.repo(repo_name))
        names = []
        for ident in ids:
            label = next((item for item in labels if str(item.get("id")) == ident or item.get("node_id") == ident), None)
            if label is None:
                raise GraphQLError(f"Could not resolve to a Label with the global id of '{ident}'.", extensions={"type": "NOT_FOUND"})
            names.append(label["name"])
        return names
