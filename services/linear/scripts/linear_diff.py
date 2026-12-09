#!/usr/bin/env python3
"""Send one read-only GraphQL corpus to live Linear and to the fake, then classify every difference."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import ssl
import sys
from pathlib import Path
from urllib.parse import urlparse

from linear.fixtures import build
from linear.local import running_server

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DATETIME = re.compile(r"^\d{4}-\d\d-\d\dT")
ACCEPTED = Path(__file__).with_name("linear_diff_accepted.json")
CASES = Path(__file__).with_name("linear_diff_cases.json")
ZERO = "00000000-0000-4000-8000-000000000000"
TEAM_FILTER = {"team": {"id": {"eq": "$team_id"}}}
BY_ID = "query($id:String!){ issue(id:$id){ %s } }"
FILTERED = "query($f:IssueFilter!){ issues(filter:$f,first:%d){ nodes{id} } }"


def case(name, query, vars=None, count=False, auth=True):
    return {"name": name, "query": query, "vars": vars or {}, "count": count, "auth": auth}


def issue_case(name, selection):
    return case(name, BY_ID % selection, {"id": "$issue_id"})


def filter_case(name, filters, first=5, count=False):
    return case(name, FILTERED % first, {"f": filters}, count)


FULL = "id identifier number title description url team{id key name} state{id name type} assignee{id name} creator{id name} project{id name} labels{nodes{id name}} comments(first:5){nodes{id body createdAt user{id name}}}"
BAD_FIRST = [("zero", 0), ("negative", -1), ("251", 251), ("1000", 1000)]

CORPUS = [
    issue_case("issue/full", FULL),
    case("issue/by-identifier", BY_ID % "id identifier", {"id": "$ident"}),
    case("issue/lowercase-identifier", BY_ID % "id", {"id": "$ident_lower"}),
    issue_case("issue/parent+children", "id parent{id identifier} children(first:3){nodes{id}}"),
    issue_case("issue/comment-parent", "comments(first:5){ nodes{ id parent{id} } pageInfo{hasNextPage endCursor} }"),
    issue_case("issue/typename", "__typename id team{__typename}"),
    issue_case("issue/skip", "id title @skip(if:true)"),
    case("issue/alias+fragment", "query A($id:String!){ x: issue(id:$id){ ...F } } fragment F on Issue { id identifier }", {"id": "$issue_id"}),
    filter_case("issues/team+number", {**TEAM_FILTER, "number": {"eq": "$number"}}, count=True),
    filter_case("issues/title-eq+team-key", {"title": {"eq": "$title"}, "team": {"key": {"eq": "$team_key"}}}, count=True),
    filter_case("issues/title-contains", {"title": {"contains": "$title_head4"}, **TEAM_FILTER}, first=50),
    filter_case("issues/title-contains-case", {"title": {"contains": "$title_head4_upper"}, **TEAM_FILTER}, first=50),
    filter_case("issues/title-eq-case", {"title": {"eq": "$title_swapcase"}, **TEAM_FILTER}, first=50, count=True),
    filter_case("issues/state-id", {"state": {"id": {"eq": "$state_id"}}, **TEAM_FILTER}),
    filter_case("issues/state-type", {"state": {"type": {"eq": "$state_type"}}, **TEAM_FILTER}),
    filter_case("issues/and", {"and": [TEAM_FILTER, {"number": {"eq": "$number"}}]}, count=True),
    filter_case("issues/or", {"or": [{"number": {"eq": "$number"}}, {"number": {"eq": "$number_plus_1"}}], **TEAM_FILTER}, count=True),
    filter_case("issues/wrong-team", {"number": {"eq": "$number"}, "team": {"id": {"eq": ZERO}}}, count=True),
    filter_case("issues/or-empty", {"or": [], **TEAM_FILTER}, first=50),
    filter_case("issues/and-empty", {"and": [], **TEAM_FILTER}, first=50),
    case("issues/no-filter", "{ issues(first:2){ nodes{id} pageInfo{hasNextPage hasPreviousPage startCursor endCursor} } }"),
    case("issues/pageInfo", FILTERED.replace("nodes{id}", "nodes{id} pageInfo{hasNextPage hasPreviousPage startCursor endCursor}") % 1, {"f": TEAM_FILTER}),
    case("team/states", "query($id:String!){ team(id:$id){ id name key states{nodes{id name type}} } }", {"id": "$team_id"}),
    case("team/by-key", "query($id:String!){ team(id:$id){ id key } }", {"id": "$team_key"}),
    case("teams/list", "{ teams(first:5){ nodes{id key name} pageInfo{hasNextPage endCursor} } }"),
    case("viewer", "{ viewer{ id name } }"),
    case("multi-root", "query($id:String!){ viewer{id} issue(id:$id){id} teams(first:1){nodes{id}} }", {"id": "$issue_id"}),
    case("err/missing-issue-uuid", f'query {{ issue(id:"{ZERO}"){{ id }} }}'),
    case("err/missing-issue-identifier", "query($k:String!){ issue(id:$k){ id } }", {"k": "$team_key"}),
    case("err/garbage-id", 'query { issue(id:"not-a-uuid"){ id } }'),
    case("err/empty-id", 'query { issue(id:""){ id } }'),
    case("err/missing-team", f'query {{ team(id:"{ZERO}"){{ id }} }}'),
    case("err/unknown-field", BY_ID % "id bogusField", {"id": "$issue_id"}),
    case("err/unknown-root", "{ bogusRoot { id } }"),
    case("err/syntax", "{ issue(id: "),
    case("err/missing-required-arg", "{ issue { id } }"),
    case("err/wrong-arg-type", "query { issue(id: 5){ id } }"),
    case("err/missing-variable", "query($id:String!){ issue(id:$id){ id } }"),
    case("err/no-selection", "query($id:String!){ issue(id:$id) }", {"id": "$issue_id"}),
    filter_case("err/bad-filter-field", {"bogus": {"eq": 1}}, 1),
    filter_case("err/bad-filter-comparator", {"number": {"contains": "x"}}, 1),
    filter_case("err/number-eq-string", {"number": {"eq": "x"}}, 1),
    case("err/after-garbage", 'query($f:IssueFilter!){ issues(filter:$f,first:1,after:"garbage"){ nodes{id} } }', {"f": TEAM_FILTER}),
    case("err/after-unknown-uuid", f'query($f:IssueFilter!){{ issues(filter:$f,first:1,after:"{ZERO}"){{ nodes{{id}} }} }}', {"f": TEAM_FILTER}),
    case("err/unauthenticated", "{ viewer{id} }", auth=False),
    *[case(f"err/first-{label}", FILTERED % value, {"f": TEAM_FILTER}) for label, value in BAD_FIRST],
    *[
        issue_case(f"probe/Issue.{field}", field)
        for field in "priority priorityLabel estimate archivedAt completedAt canceledAt startedAt dueDate branchName trashed sortOrder snoozedUntilAt autoArchivedAt customerTicketCount".split()
    ],
    *[
        issue_case(f"probe/Issue.{sel}", sel)
        for sel in [
            "cycle{id}",
            "assignee{email}",
            "assignee{displayName}",
            "state{color}",
            "state{position}",
            "labels{nodes{color}}",
            "team{color}",
            "creator{email}",
            "attachments{nodes{id}}",
            "history{nodes{id}}",
            "subscribers{nodes{id}}",
            "relations{nodes{id}}",
            "project{state}",
            "comments{nodes{editedAt}}",
            "comments{nodes{resolvedAt}}",
        ]
    ],
    *[
        case(f"probe/root/{root.split('(')[0].split('{')[0]}", "{ " + root + " }")
        for root in [
            "users(first:1){nodes{id}}",
            "projects(first:1){nodes{id}}",
            "workflowStates(first:1){nodes{id}}",
            "issueLabels(first:1){nodes{id}}",
            "comments(first:1){nodes{id}}",
            "cycles(first:1){nodes{id}}",
            "organization{id}",
            'searchIssues(term:"a",first:1){nodes{id}}',
            'user(id:"me"){id}',
        ]
    ],
    case("probe/issues/orderBy", "{ issues(first:1, orderBy: updatedAt){ nodes{id} } }"),
    case("probe/issues/includeArchived", "{ issues(first:1, includeArchived:true){ nodes{id} } }"),
    case("probe/issues/last", "{ issues(last:1){ nodes{id} } }"),
    case("probe/issues/edges", "{ issues(first:1){ edges{ cursor node{id} } } }"),
    filter_case("probe/issues/filter-assignee-null", {"assignee": {"null": True}, **TEAM_FILTER}, 1),
    filter_case("probe/issues/filter-priority", {"priority": {"eq": 1}}, 1),
    filter_case("probe/issues/filter-createdAt", {"createdAt": {"gt": "2020-01-01T00:00:00.000Z"}}, 1),
    filter_case("probe/issues/filter-number-in", {"number": {"in": ["$number"]}, **TEAM_FILTER}, 1),
    filter_case("probe/issues/filter-id-in", {"id": {"in": ["$issue_id"]}}, 1),
    filter_case("probe/issues/filter-title-startsWith", {"title": {"startsWith": "a"}, **TEAM_FILTER}, 1),
    case("probe/team/issues", "query($id:String!){ team(id:$id){ issues(first:1){ nodes{id} } } }", {"id": "$team_id"}),
    case("probe/team/members", "query($id:String!){ team(id:$id){ members{ nodes{id} } } }", {"id": "$team_id"}),
    case("probe/viewer/email", "{ viewer{ email } }"),
    case("probe/viewer/assignedIssues", "{ viewer{ assignedIssues(first:1){nodes{id}} } }"),
]


def shape(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "uuid" if UUID.match(value) else "datetime" if DATETIME.match(value) else "url" if value.startswith("http") else "str"
    if isinstance(value, list):
        return ["EMPTY"] if not value else sorted({json.dumps(shape(item), sort_keys=True) for item in value})
    if isinstance(value, dict):
        return {key: shape(item) for key, item in sorted(value.items())}
    return "?"


def count_nodes(value):
    if isinstance(value, dict):
        return {key: len(item["nodes"]) if isinstance(item, dict) and isinstance(item.get("nodes"), list) else count_nodes(item) for key, item in value.items()}
    return None


class Side:
    def __init__(self, name, host, port, tls, token, host_header=None):
        self.name, self.host, self.port, self.tls, self.token, self.host_header = name, host, port, tls, token, host_header

    def post(self, query, variables=None, auth=True):
        if re.search(r"\bmutation\b", query):
            raise SystemExit("refusing to send a mutation")
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization" if self.tls else "X-Doubleagent-Run-Token"] = f"Bearer {self.token}" if self.tls else self.token
        if self.host_header:
            headers["Host"] = self.host_header
        conn = http.client.HTTPSConnection(self.host, self.port, context=ssl.create_default_context(), timeout=30) if self.tls else http.client.HTTPConnection(self.host, self.port, timeout=30)
        conn.request("POST", "/graphql", json.dumps({"query": query, "variables": variables or {}}), headers)
        response = conn.getresponse()
        raw = response.read()
        try:
            return response.status, json.loads(raw)
        except ValueError:
            return response.status, {"_raw": raw[:80].decode("latin1")}


def context(side, key):
    status, reply = side.post("query($k:String!){ issue(id:$k){ id identifier number title team{id key} state{id type} } }", {"k": key})
    issue = reply["data"]["issue"]
    title = issue["title"]
    return {
        "issue_id": issue["id"],
        "ident": issue["identifier"],
        "ident_lower": issue["identifier"].lower(),
        "number": issue["number"],
        "number_plus_1": issue["number"] + 1,
        "title": title,
        "title_swapcase": title.swapcase(),
        "title_head4": title[:4],
        "title_head4_upper": title[:4].upper(),
        "team_id": issue["team"]["id"],
        "team_key": issue["team"]["key"],
        "state_id": issue["state"]["id"],
        "state_type": issue["state"]["type"],
    }


def fill(value, ctx):
    if isinstance(value, str) and value.startswith("$"):
        return ctx[value[1:]]
    if isinstance(value, dict):
        return {key: fill(item, ctx) for key, item in value.items()}
    if isinstance(value, list):
        return [fill(item, ctx) for item in value]
    return value


def summary(status, reply):
    if "errors" in reply:
        error, ext = reply["errors"][0], reply["errors"][0].get("extensions") or {}
        return {
            "http": status,
            "data": "null" if reply.get("data") is None else "present",
            "code": ext.get("code"),
            "type": ext.get("type"),
            "message": error.get("message", ""),
            "path": error.get("path"),
            "ext_keys": sorted(ext),
            "n_errors": len(reply["errors"]),
        }
    return {"http": status, "data": shape(reply.get("data")), "counts": count_nodes(reply.get("data"))}


def walk(live, fake, path, out):
    if live == fake:
        return
    if isinstance(live, dict) and isinstance(fake, dict):
        for key in sorted(set(live) | set(fake)):
            if key not in fake:
                out.append(("SHAPE", f"{path}.{key} missing in fake"))
            elif key not in live:
                out.append(("SHAPE", f"{path}.{key} extra in fake"))
            else:
                walk(live[key], fake[key], f"{path}.{key}", out)
    elif "null" in (live, fake) or ["EMPTY"] in (live, fake):
        return
    else:
        out.append(("SHAPE", f"{path}: live={json.dumps(live)[:50]} fake={json.dumps(fake)[:50]}"))


def compare(spec, live, fake):
    found = []
    if live["http"] != fake["http"]:
        found.append(
            (
                "GAP" if fake["http"] == 404 and live["http"] == 200 and "code" not in live else "STATUS",
                f"live={live['http']} fake={fake['http']}" + (f" ({fake['message'][:70]})" if "message" in fake else ""),
            )
        )
    if ("code" in live) != ("code" in fake):
        if not found:
            found.append(("ENVELOPE", f"live {'errors' if 'code' in live else 'answers'}, fake {'errors' if 'code' in fake else 'answers'}"))
    elif "code" in live:
        for key in ("code", "type", "ext_keys", "path", "data", "n_errors"):
            if live[key] != fake[key]:
                found.append(("ENVELOPE", f"{key}: live={live[key]!r} fake={fake[key]!r}"))
        if live["message"] != fake["message"]:
            found.append(("MESSAGE", f"live={live['message'][:90]!r} fake={fake['message'][:90]!r}"))
    else:
        walk(live["data"], fake["data"], "$", found)
        if spec["count"] and live["counts"] != fake["counts"]:
            found.append(("COUNT", f"live={live['counts']} fake={fake['counts']}"))
    return found


def invariants(side, ctx):
    failed = []
    page = "query($f:IssueFilter!,$a:String){ issues(filter:$f,first:1,after:$a){ nodes{id} pageInfo{hasNextPage endCursor} } }"
    whole = side.post(FILTERED % 3, {"f": fill(TEAM_FILTER, ctx)})[1]["data"]["issues"]["nodes"]
    ids, after = [], None
    for _ in range(len(whole)):
        got = side.post(page, {"f": fill(TEAM_FILTER, ctx), "a": after})[1]["data"]["issues"]
        ids += [node["id"] for node in got["nodes"]]
        after = got["pageInfo"]["endCursor"]
    if ids != [node["id"] for node in whole]:
        failed.append("paging first:1 repeated differs from one larger page")
    if after is not None and not UUID.match(after):
        failed.append("cursor is not a UUID")
    by_uuid = side.post(BY_ID % "id", {"id": ctx["issue_id"]})[1]["data"]["issue"]["id"]
    if side.post(BY_ID % "id", {"id": ctx["ident"]})[1]["data"]["issue"]["id"] != by_uuid:
        failed.append("identifier and UUID lookups return different issues")
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--extra", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    corpus = CORPUS + json.loads(CASES.read_text()) + (json.loads(args.extra.read_text()) if args.extra else [])
    live = Side("live", "api.linear.app", 443, True, os.environ["LINEAR_API_KEY"])
    probe = live.post("{ issues(first:50){ nodes{ identifier assignee{id} project{id} parent{id} labels{nodes{id}} comments(first:3){nodes{id}} } } }")[1]
    rich = lambda node: bool(node["comments"]["nodes"]) * 2 + bool(node["assignee"]) + bool(node["project"]) + bool(node["parent"]) + bool(node["labels"]["nodes"])
    live_key = max(probe["data"]["issues"]["nodes"], key=rich)["identifier"]
    with running_server(build()) as (url, _, run):
        parsed = urlparse(url)
        fake = Side("fake", parsed.hostname, parsed.port, False, run.token, host_header="127.0.0.1")
        live_ctx, fake_ctx = context(live, live_key), context(fake, "ACME-1")
        rows = {"SAME": []}
        for spec in corpus:
            try:
                results = [summary(*side.post(spec["query"], fill(spec["vars"], ctx), spec["auth"])) for side, ctx in ((live, live_ctx), (fake, fake_ctx))]
            except Exception as exc:
                rows.setdefault("HARNESS", []).append({"name": spec["name"], "found": [("HARNESS", repr(exc)[:120])]})
                continue
            found = compare(spec, *results)
            rows.setdefault("DIFF" if found else "SAME", []).append({"name": spec["name"], "found": found})
        failed = {"live": invariants(live, live_ctx), "fake": invariants(fake, fake_ctx)}
    accepted = json.loads(ACCEPTED.read_text())
    diffs = rows.get("DIFF", []) + rows.get("HARNESS", [])

    def allowed(row):
        return row["name"] in accepted["cases"] or all(kind in accepted["classes"] for kind, _ in row["found"])

    unexpected = [row for row in diffs if not allowed(row)]
    stale = sorted(set(accepted["cases"]) - {row["name"] for row in diffs})
    by_class = {}
    for row in unexpected:
        for kind, detail in row["found"]:
            by_class.setdefault(kind, []).append((row["name"], detail))
    broken = bool(unexpected or failed["live"] or failed["fake"])
    if args.json:
        json.dump({"total": len(corpus), "same": len(rows["SAME"]), "accepted": len(diffs) - len(unexpected), "unexpected": by_class, "stale": stale, "invariants": failed}, sys.stdout, indent=1)
        sys.exit(int(broken))
    print(f"{len(corpus)} cases, {len(rows['SAME'])} same, {len(diffs) - len(unexpected)} accepted, {len(unexpected)} unexpected; invariants failed live={failed['live']} fake={failed['fake']}")
    for kind in ("STATUS", "ENVELOPE", "SHAPE", "COUNT", "MESSAGE", "GAP", "HARNESS"):
        if kind in by_class:
            print(f"\n== {kind} ({len(by_class[kind])})")
            for name, detail in by_class[kind]:
                print(f"- {name}: {detail}")
    if stale:
        print(f"\naccepted but now matching live (remove from linear_diff_accepted.json): {', '.join(stale)}")
    sys.exit(int(broken))


if __name__ == "__main__":
    main()
