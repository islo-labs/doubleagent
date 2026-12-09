"""GitHub issue search syntax, shared by the REST /search/issues route and GraphQL search(type: ISSUE).

A qualifier the world cannot answer is reported, never ignored: ignoring it returns objects the agent
asked to exclude, which looks like a successful search.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Accepted and without effect on which objects match.
_IGNORED = {"archived", "fork"}
_STATES = {"open", "closed", "merged", "draft", "unmerged"}


@dataclass
class Query:
    words: list[str] = field(default_factory=list)
    repos: list[str] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)  # subset of {"issue", "pr"}
    states: set[str] = field(default_factory=set)
    labels: list[list[str]] = field(default_factory=list)  # every entry must match; names inside an entry are alternatives
    not_labels: list[str] = field(default_factory=list)
    people: dict[str, list[str]] = field(default_factory=dict)  # author, assignee, review-requested, involves, ...
    refs: dict[str, str] = field(default_factory=dict)  # base, head
    fields: set[str] = field(default_factory=set)  # in: title / body
    owners: list[str] = field(default_factory=list)
    drafts: bool | None = None
    no_assignee: bool = False
    no_label: bool = False
    no_milestone: bool = False
    milestones: list[str] = field(default_factory=list)
    compares: list[tuple[str, str]] = field(default_factory=list)  # (created|updated|closed|comments, spec like >=2026-01-01)
    alternatives: list[list[str]] = field(default_factory=list)  # free-text groups joined by OR (words holds the first group)
    sort: tuple[str, bool] | None = None  # (field, descending); None keeps the world's order
    unsupported: list[str] = field(default_factory=list)


def _tokens(text: str) -> list[str]:
    return re.findall(r'(?:[^\s"]+:)?"[^"]*"|\S+', text)


def parse(text: str, viewer: str) -> Query:
    query = Query()
    for token in _tokens(text):
        if '"' not in token:
            token = token.strip("()")  # gh wraps free text as "( words )"; grouping is not modelled
        if not token or token == "-":
            continue
        if token == "OR":
            if not query.alternatives:
                query.alternatives.append(list(query.words))
            query.alternatives.append([])
            continue
        negated = token.startswith("-") and ":" in token
        body = token[1:] if negated else token
        if ":" not in body:
            query.words.append(body.strip('"').lower())
            if query.alternatives:
                query.alternatives[-1].append(body.strip('"').lower())
            continue
        key, value = body.split(":", 1)
        value = value.strip('"')
        value = viewer if value == "@me" else value
        key = key.lower()
        if key in _IGNORED:
            continue
        if negated and key != "label":
            query.unsupported.append(token)
        elif key == "repo":
            query.repos.append(value)
        elif key in ("is", "state", "type"):
            lowered = value.lower()
            if lowered in ("issue", "pr", "pull-request"):
                query.kinds.add("issue" if lowered == "issue" else "pr")
            elif lowered in _STATES:
                query.states.add(lowered)
            else:
                query.unsupported.append(token)
        elif key in ("user", "org"):
            query.owners.append(value)
        elif key == "label":
            if negated:
                query.not_labels.append(value.lower())
            else:
                query.labels.append([name.lower() for name in value.split(",")])
        elif key in ("author", "assignee", "review-requested", "involves", "commenter", "mentions"):
            query.people.setdefault(key, []).append(value.lower())
        elif key == "no" and value in ("assignee", "label", "milestone"):
            setattr(query, "no_" + value, True)
        elif key == "milestone":
            query.milestones.append(value.lower())
        elif key in ("created", "updated", "closed", "comments"):
            query.compares.append((key, value))
        elif key in ("base", "head"):
            query.refs[key] = value
        elif key == "in":
            query.fields.update(part for part in value.split(","))
        elif key == "draft":
            query.drafts = value.lower() == "true"
        elif key == "sort":
            name, _, direction = value.partition("-")
            if name in ("created", "updated", "comments"):
                query.sort = (name, direction != "asc")
            elif name != "best":
                query.unsupported.append(token)
        else:
            query.unsupported.append(token)
    return query


def _logins(people) -> set[str]:
    return {person.get("login", "").lower() for person in people if isinstance(person, dict)}


def matches(query: Query, repo_name: str, kind: str, obj: dict, comments: list[dict] | None = None) -> bool:
    """Whether an issue (kind 'issue') or pull request (kind 'pr') satisfies the query."""
    if query.repos and repo_name not in query.repos:
        return False
    if query.owners and repo_name.split("/")[0] not in query.owners:
        return False
    if query.kinds and kind not in query.kinds:
        return False
    merged = bool(obj.get("merged") or obj.get("merged_at"))
    state = "merged" if merged else str(obj.get("state", "open")).lower()
    for wanted in query.states:
        if wanted == "open" and state != "open":
            return False
        if wanted == "closed" and state not in ("closed", "merged"):
            return False
        if wanted == "merged" and not merged:
            return False
        if wanted == "unmerged" and merged:
            return False
        if wanted == "draft" and not obj.get("draft"):
            return False
    if query.drafts is not None and bool(obj.get("draft")) != query.drafts:
        return False
    names = {label.get("name", "").lower() for label in obj.get("labels", [])}
    if any(not (names & set(alternatives)) for alternatives in query.labels):
        return False
    if names & set(query.not_labels):
        return False
    author = obj.get("user", {}).get("login", "").lower()
    assignees, reviewers = _logins(obj.get("assignees", [])), _logins(obj.get("requested_reviewers", []))
    commenters = {c.get("user", {}).get("login", "").lower() for c in comments or []}
    checks = {"author": {author}, "assignee": assignees, "review-requested": reviewers, "commenter": commenters, "involves": {author} | assignees | reviewers | commenters, "mentions": set()}
    for key, wanted in query.people.items():
        if key == "mentions":
            if not any(f"@{name}" in (obj.get("body") or "").lower() for name in wanted):
                return False
        elif not (checks[key] & set(wanted)):
            return False
    if query.no_assignee and assignees:
        return False
    if "base" in query.refs and obj.get("base", {}).get("ref") != query.refs["base"]:
        return False
    if "head" in query.refs and obj.get("head", {}).get("ref") != query.refs["head"]:
        return False
    milestone = (obj.get("milestone") or {}).get("title", "").lower()
    if query.milestones and milestone not in query.milestones or query.no_milestone and milestone or query.no_label and names:
        return False
    for key, spec in query.compares:
        value = obj.get("comments") if key == "comments" else obj.get({"created": "created_at", "updated": "updated_at", "closed": "closed_at"}[key])
        if not _compare(value, spec):
            return False
    if query.words:
        fields = query.fields or {"title", "body"}
        text = " ".join(str(obj.get(key) or "") for key in ("title", "body") if key in fields).lower()
        stems = {_stem(token) for token in re.findall(r"\w+", text)}
        groups = query.alternatives or [query.words]
        if not any(all(word in text or _stem(word) in stems for word in group) for group in groups if group):
            return False
    return True


def _compare(value, spec: str) -> bool:
    """A numeric or date qualifier value: N, >N, >=N, <N, <=N, A..B (with * for open ends)."""
    if value in (None, ""):
        return False

    def norm(text):
        return int(text) if isinstance(value, int) else text

    try:
        if ".." in spec:
            low, high = spec.split("..", 1)
            return (low == "*" or _at_least(value, norm(low))) and (high == "*" or _at_most(value, norm(high)))
        for operator in (">=", "<=", ">", "<"):
            if spec.startswith(operator):
                limit = norm(spec[len(operator) :])
                return {
                    ">=": _at_least(value, limit),
                    "<=": _at_most(value, limit),
                    ">": _at_least(value, limit) and not _at_most(value, limit),
                    "<": _at_most(value, limit) and not _at_least(value, limit),
                }[operator]
        limit = norm(spec)
        return _at_least(value, limit) and _at_most(value, limit)
    except ValueError:
        return False


def _at_least(value, limit) -> bool:
    return value >= limit if isinstance(value, int) else value[: len(limit)] >= limit


def _at_most(value, limit) -> bool:
    return value <= limit if isinstance(value, int) else value[: len(limit)] <= limit


def _stem(word: str) -> str:
    """GitHub matches inflections ("flickering" finds "flickers"); a crude suffix strip is enough here."""
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def order(query: Query, items: list[dict]) -> list[dict]:
    if query.sort is None:
        return items
    key, descending = query.sort
    field_name = {"created": "created_at", "updated": "updated_at"}.get(key)
    if key == "comments":
        return sorted(items, key=lambda item: item.get("comments", 0) if isinstance(item.get("comments"), int) else 0, reverse=descending)
    return sorted(items, key=lambda item: item.get(field_name) or "", reverse=descending)
