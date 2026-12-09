#!/usr/bin/env python3
"""Record a GraphQL write corpus against a scratch Linear workspace, or compare the fake against that recording."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import http.client
import json
import re
import secrets
import ssl
import sys
from pathlib import Path
from urllib.parse import urlparse

from graphql import FieldNode, OperationDefinitionNode, OperationType, parse, value_from_ast_untyped

from linear.fixtures import build
from linear.local import running_server
from scripts.linear_diff import shape

CASES = Path(__file__).with_name("linear_write_cases.json")
ACCEPTED = Path(__file__).with_name("linear_write_accepted.json")
ENV = Path("~/.config/linear-scratch/env")
ZERO = "00000000-0000-4000-8000-000000000000"
ZERO_UUID = re.compile(r"0{8}-0{4}-[0-9a-f]0{3}-[0-9a-f]0{3}-0{12}")
ORGANIZATION, TEAM_KEY = "check_onboarding", "CHE"
CAP = 250
STATE_TYPES = ("backlog", "unstarted", "started", "completed", "canceled")
ALLOWED = {"issueCreate", "issueUpdate", "commentCreate", "issueDelete"}
INPUT_KEYS = {"issueCreate": {"title", "description", "teamId", "stateId", "parentId"}, "issueUpdate": {"stateId"}, "commentCreate": {"body", "issueId", "parentId"}}
LITERAL = {"title", "description", "body", "type", "__typename"}
ERROR_FIELDS = ("code", "type", "statusCode", "userError", "userPresentableMessage")
PLACEHOLDER = re.compile(r"\$([a-z][a-z0-9_]*)")
PREFLIGHT = "{ organization{ name } teams(first:50){ nodes{ id key name } } viewer{ id name } }"
TEAM = "query($id:String!){ team(id:$id){ id defaultIssueState{ id } states(first:100){ nodes{ id name type } } } }"
FIND = "query($f:IssueFilter!){ issues(filter:$f,first:250){ nodes{ id trashed } } }"
DELETE = "mutation($id:String!){ issueDelete(id:$id){ success } }"


class Unsafe(Exception):
    pass


def fill(value, ctx):
    if isinstance(value, str):
        if whole := PLACEHOLDER.fullmatch(value):
            return ctx[whole[1]]
        return PLACEHOLDER.sub(lambda match: str(ctx[match[1]]), value)
    if isinstance(value, dict):
        return {key: fill(item, ctx) for key, item in value.items()}
    if isinstance(value, list):
        return [fill(item, ctx) for item in value]
    return value


def pick(data, path):
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def capture(ctx, data, captures):
    for name, path in captures.items():
        value = pick(data, path)
        if value is None:
            continue
        ctx[name] = value
        if isinstance(value, int) and not isinstance(value, bool):
            ctx[name + "_next"] = value + 1


def bounded(value):
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])")


def subst(text, ctx):
    for name, value in sorted(((name, value) for name, value in ctx.items() if isinstance(value, str) and len(value) >= 3), key=lambda pair: -len(pair[1])):
        text = bounded(value).sub("$" + name, text)
    return re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "uuid", text, flags=re.IGNORECASE)


def reduce(value, ctx, key=None):
    if isinstance(value, dict):
        out = {name: reduce(item, ctx, name) for name, item in sorted(value.items())}
        if "createdAt" in value and value.get("updatedAt") == value["createdAt"] and not str(out["updatedAt"]).startswith("$"):
            out["updatedAt"] = "=createdAt"
        return out
    if isinstance(value, list):
        return [reduce(item, ctx) for item in value]
    if isinstance(value, bool) or value is None:
        return shape(value) if value is None else value
    if isinstance(value, int | float):
        if key == "number":
            name = next((name for name, known in ctx.items() if known == value and not isinstance(known, bool | str)), None)
            if name:
                return "$" + name
        return shape(value)
    name = next((name for name, known in ctx.items() if known == value), None)
    if name:
        return "$" + name
    if key in LITERAL:
        return subst(value, ctx)
    if key == "url":
        segment = value.rstrip("/").rsplit("/", 1)[-1]
        slug, _, anchor = segment.partition("#")
        return "url:" + subst(slug, ctx) + ("#" + anchor.split("-", 1)[0] if anchor else "")
    return shape(value)


def reduce_error(error, ctx):
    ext = error.get("extensions") or {}
    out = {"message": subst(str(error.get("message", "")), ctx), "path": error.get("path"), "ext_keys": sorted(ext)}
    for field in ERROR_FIELDS:
        if field in ext:
            out[field] = subst(ext[field], ctx) if isinstance(ext[field], str) else ext[field]
    return out


def reduce_reply(status, body, ctx):
    if not isinstance(body, dict):
        return {"http": status, "body": "not json"}
    out = {"http": status, "data": reduce(body["data"], ctx) if "data" in body else "absent"}
    if "errors" in body:
        out["errors"] = [reduce_error(error, ctx) for error in body["errors"]]
    return out


def operations(query, variables=None):
    """(alias, field name, argument values, field node) for every root field of every mutation in the document."""
    found = []
    for definition in parse(query).definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        if definition.operation == OperationType.SUBSCRIPTION:
            raise Unsafe("refusing a subscription")
        if definition.operation != OperationType.MUTATION:
            continue
        for selection in definition.selection_set.selections:
            if not isinstance(selection, FieldNode):
                raise Unsafe("refusing a fragment at the mutation root")
            args = {arg.name.value: value_from_ast_untyped(arg.value, variables or {}) for arg in selection.arguments}
            found.append((selection.alias.value if selection.alias else selection.name.value, selection.name.value, args, selection))
    return found


def selects_id(field, name):
    for child in field.selection_set.selections if field.selection_set else ():
        if isinstance(child, FieldNode) and child.name.value == name and child.selection_set:
            return any(isinstance(leaf, FieldNode) and leaf.name.value == "id" for leaf in child.selection_set.selections)
    return False


def context(team, states, default, viewer, run):
    ctx = {"team_id": team["id"], "team_key": team["key"], "team_name": team["name"], "viewer_id": viewer["id"], "viewer_name": viewer["name"], "state_default": default}
    for kind in STATE_TYPES:
        state = next((state for state in states if state["type"] == kind), None)
        if state:
            ctx[f"state_{kind}"] = state["id"]
            ctx[f"state_{kind}_name"] = state["name"]
    return {**ctx, "zero": ZERO, "run": run}


def digest(case):
    return hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()[:12]


def run_case(client, case, ctx):
    local, out = dict(ctx), []
    for step in case["steps"]:
        try:
            variables = fill(step.get("vars", {}), local)
        except KeyError as missing:
            out.append({"skipped": f"no ${missing.args[0]}"})
            continue
        status, body = client.post(step["query"], variables)
        capture(local, body.get("data") if isinstance(body, dict) else None, step.get("capture", {}))
        out.append(reduce_reply(status, body, local))
    return out


def run_corpus(client, ctx, cases):
    return [{"name": case["name"], "digest": digest(case), "steps": run_case(client, case, ctx)} for case in cases]


def read_key(path):
    for line in Path(path).expanduser().read_text().splitlines():
        name, _, value = line.strip().partition("=")
        if name.removeprefix("export ").strip() == "LINEAR_SCRATCH_API_KEY" and value.strip().strip("'\""):
            return value.strip().strip("'\"")
    raise SystemExit(f"no LINEAR_SCRATCH_API_KEY line in {path}")


def https_post(payload, headers):
    conn = http.client.HTTPSConnection("api.linear.app", 443, context=ssl.create_default_context(), timeout=30)
    conn.request("POST", "/graphql", payload, headers)
    response = conn.getresponse()
    raw = response.read()
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, {"_raw": raw[:80].decode("latin1")}


class Live:
    """The only path to live Linear: every document passes the guards before it is sent."""

    def __init__(self, key, run, send=https_post):
        self._key, self.run, self._send = key, run, send
        self.sent, self.verified, self.cleaning = 0, False, False
        self.team_id, self.state_ids, self.tenant = None, set(), set()
        self.created, self.targets, self.comments = [], set(), set()

    def __repr__(self):
        return f"Live(run={self.run!r}, sent={self.sent})"

    def post(self, query, variables=None):
        found = operations(query, variables)
        for _, name, args, field in found:
            self.check(name, args, field)
        reserve = 0 if self.cleaning else len(self.created) + 2 * len(found) + 4
        if self.sent + 1 + reserve > CAP:
            raise Unsafe(f"request cap of {CAP} reached")
        self.sent += 1
        status, body = self._send(json.dumps({"query": query, "variables": variables or {}}), {"Content-Type": "application/json", "Authorization": self._key})
        data = body.get("data") if isinstance(body, dict) else None
        for alias, name, _, _ in found:
            payload = data.get(alias) if isinstance(data, dict) else None
            if name == "issueCreate" and isinstance(payload, dict) and isinstance(payload.get("issue"), dict):
                self.register(payload["issue"])
            if name == "commentCreate" and isinstance(payload, dict) and isinstance(payload.get("comment"), dict):
                self.comments.add(payload["comment"]["id"])
                self.tenant.add(payload["comment"]["id"])
        return status, body

    def register(self, issue):
        if issue["id"] not in self.created:
            self.created.append(issue["id"])
        self.targets.update(value for value in (issue.get("id"), issue.get("identifier")) if value)
        self.tenant.update(value for value in (issue.get("id"), issue.get("identifier")) if value)

    def target(self, value, known):
        return isinstance(value, str) and (value in known or bool(ZERO_UUID.fullmatch(value)))

    def check(self, name, args, field):
        if name not in ALLOWED:
            raise Unsafe(f"refusing mutation {name}")
        if not self.verified:
            raise Unsafe("refusing a mutation before the workspace is verified")
        if name == "issueDelete":
            if not self.cleaning or args.get("id") not in self.created:
                raise Unsafe("issueDelete is for cleanup of issues created in this run only")
            return
        values = args.get("input")
        if not isinstance(values, dict) or not set(values) <= INPUT_KEYS[name]:
            raise Unsafe(f"refusing {name} input fields outside {sorted(INPUT_KEYS[name])}")
        state = values.get("stateId")
        if state is not None and not self.target(state, self.state_ids):
            raise Unsafe(f"refusing {name} with a state outside the scratch team")
        if name == "issueCreate":
            title = values.get("title")
            if values.get("teamId") != self.team_id and not self.target(values.get("teamId"), set()):
                raise Unsafe("refusing issueCreate outside the scratch team")
            if not isinstance(title, str) or not (title.strip().startswith(f"PROBE-{self.run}") or not title.strip()):
                raise Unsafe(f"refusing issueCreate without the PROBE-{self.run} title prefix")
            if values.get("parentId") is not None and not self.target(values["parentId"], self.targets):
                raise Unsafe("refusing issueCreate with a parent not created in this run")
            if not selects_id(field, "issue"):
                raise Unsafe("issueCreate must select issue { id } so cleanup can find it")
        if name == "issueUpdate" and not self.target(args.get("id"), self.targets):
            raise Unsafe("refusing issueUpdate of an issue not created in this run")
        if name == "commentCreate":
            if not self.target(values.get("issueId"), self.targets):
                raise Unsafe("refusing commentCreate on an issue not created in this run")
            if values.get("parentId") is not None and not self.target(values["parentId"], self.comments):
                raise Unsafe("refusing commentCreate with a parent not created in this run")

    def preflight(self):
        status, body = self.post(PREFLIGHT)
        data = body.get("data") if isinstance(body, dict) else None
        if status != 200 or not data:
            raise Unsafe(f"preflight read failed (HTTP {status})")
        teams = data["teams"]["nodes"]
        if data["organization"]["name"] != ORGANIZATION:
            raise Unsafe(f"organization is not {ORGANIZATION}; nothing written")
        if len(teams) != 1 or teams[0]["key"] != TEAM_KEY:
            raise Unsafe(f"the workspace must have exactly one team, {TEAM_KEY}; nothing written")
        team = self.post(TEAM, {"id": teams[0]["id"]})[1]["data"]["team"]
        states = team["states"]["nodes"]
        default = (team.get("defaultIssueState") or {}).get("id") or next((state["id"] for kind in ("backlog", "unstarted") for state in states if state["type"] == kind), None)
        self.team_id, self.state_ids = team["id"], {state["id"] for state in states}
        ctx = context(teams[0], states, default, data["viewer"], self.run)
        self.tenant.update({value for name, value in ctx.items() if isinstance(value, str) and name not in ("zero", "run")} | {data["organization"]["name"]})
        self.verified = True
        return ctx, "defaultIssueState" if team.get("defaultIssueState") else "first backlog or unstarted state"

    def leftovers(self):
        found = self.post(FIND, {"f": {"team": {"id": {"eq": self.team_id}}, "title": {"startsWith": f"PROBE-{self.run}"}}})[1]
        return [node["id"] for node in ((found.get("data") or {}).get("issues") or {}).get("nodes", []) if not node.get("trashed")]

    def cleanup(self):
        self.cleaning = True
        try:
            for uid in self.leftovers():
                self.register({"id": uid})
        except Exception as exc:
            print(f"cleanup: could not search for uncaptured issues ({type(exc).__name__})", file=sys.stderr)
        deleted = 0
        for uid in reversed(self.created):
            try:
                status, body = self.post(DELETE, {"id": uid})
                deleted += bool(status == 200 and ((body.get("data") or {}).get("issueDelete") or {}).get("success"))
            except Exception as exc:
                print(f"cleanup: delete failed ({type(exc).__name__})", file=sys.stderr)
        remaining = len(self.leftovers())
        return {"created": len(self.created), "deleted": deleted, "remaining": remaining}


def assert_clean(text, values):
    for value in values:
        if value and bounded(value).search(text):
            raise Unsafe("the fixture would contain a tenant value or the credential; not written")


def record(path, env=ENV, cases=None, send=https_post):
    cases = cases if cases is not None else json.loads(CASES.read_text())
    live = Live(read_key(env), secrets.token_hex(4), send)
    report = None
    try:
        ctx, default_source = live.preflight()
        results = run_corpus(live, ctx, cases)
    finally:
        if live.verified:
            report = live.cleanup()
            print(f"cleanup: created {report['created']}, deleted {report['deleted']}, remaining {report['remaining']}; {live.sent} requests")
    if report["remaining"]:
        raise SystemExit("cleanup left PROBE issues behind; fixture not written")
    text = json.dumps({"meta": {"default_state": default_source, "requests": live.sent, **report}, "cases": results}, indent=1, ensure_ascii=False) + "\n"
    assert_clean(text, live.tenant | {live._key})
    Path(path).write_text(text)
    print(f"recorded {len(results)} cases, {sum(len(case['steps']) for case in results)} steps to {path}")


class Fake:
    def __init__(self, host, port, token):
        self.host, self.port, self.token = host, port, token

    def post(self, query, variables=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
        conn.request(
            "POST",
            "/graphql",
            json.dumps({"query": query, "variables": variables or {}}),
            {"Content-Type": "application/json", "X-Doubleagent-Run-Token": self.token, "X-Original-Host": "api.linear.app"},
        )
        response = conn.getresponse()
        raw = response.read()
        try:
            return response.status, json.loads(raw)
        except ValueError:
            return response.status, {"_raw": raw[:80].decode("latin1")}


def against_fake(cases):
    world = build()
    team = world["teams"][0]
    ctx = context(
        team,
        [state for state in world["states"] if state["teamId"] == team["id"]],
        team["defaultStateId"],
        next(user for user in world["users"] if user["id"] == world["viewerId"]),
        secrets.token_hex(4),
    )
    with running_server(world) as (url, _, run):
        parsed = urlparse(url)
        return run_corpus(Fake(parsed.hostname, parsed.port, run.token), ctx, cases)


CLASSES = {"null", "bool", "int", "float", "uuid", "datetime", "url", "str", "?"}


def walk(live, fake, path, out):
    if live == fake:
        return
    if isinstance(live, dict) and isinstance(fake, dict):
        for key in sorted(set(live) | set(fake)):
            if key not in fake or key not in live:
                out.append(("SHAPE", f"{path}.{key} {'missing in' if key not in fake else 'extra in'} fake"))
            else:
                walk(live[key], fake[key], f"{path}.{key}", out)
    elif isinstance(live, list) and isinstance(fake, list) and len(live) != len(fake):
        out.append(("COUNT", f"{path}: live={len(live)} fake={len(fake)}"))
    elif isinstance(live, list) and isinstance(fake, list):
        for index, (one, other) in enumerate(zip(live, fake, strict=True)):
            walk(one, other, f"{path}[{index}]", out)
    else:
        kind = "SHAPE" if isinstance(live, dict | list) or isinstance(fake, dict | list) or {live, fake} <= CLASSES else "VALUE"
        out.append((kind, f"{path}: live={json.dumps(live, ensure_ascii=False)[:70]} fake={json.dumps(fake, ensure_ascii=False)[:70]}"))


def compare_step(live, fake):
    found = []
    if "skipped" in live or "skipped" in fake:
        return [] if live == fake else [("HARNESS", f"live={live.get('skipped', 'ran')} fake={fake.get('skipped', 'ran')}")]
    if live["http"] != fake["http"]:
        gap = fake["http"] == 404 and live["http"] == 200 and "errors" not in live
        found.append(("GAP" if gap else "STATUS", f"live={live['http']} fake={fake['http']}" + (f" ({fake['errors'][0]['message'][:70]})" if fake.get("errors") else "")))
        if gap:
            return found
    if ("errors" in live) != ("errors" in fake):
        found.append(("ENVELOPE", f"live {'errors' if 'errors' in live else 'answers'}, fake {'errors' if 'errors' in fake else 'answers'}"))
    elif "errors" in live:
        if len(live["errors"]) != len(fake["errors"]):
            found.append(("ENVELOPE", f"n_errors: live={len(live['errors'])} fake={len(fake['errors'])}"))
        for index, (one, other) in enumerate(zip(live["errors"], fake["errors"], strict=False)):
            for key in ("path", "ext_keys", "code", "type", "statusCode", "userError"):
                if one.get(key) != other.get(key):
                    found.append(("ENVELOPE", f"errors[{index}].{key}: live={one.get(key)!r} fake={other.get(key)!r}"))
            for key in ("message", "userPresentableMessage"):
                if one.get(key) != other.get(key):
                    found.append(("MESSAGE", f"errors[{index}].{key}: live={str(one.get(key))[:90]!r} fake={str(other.get(key))[:90]!r}"))
    walk(live.get("data"), fake.get("data"), "$", found)
    return found


def compare(recorded, ran):
    by_name = {case["name"]: case for case in ran}
    rows = []
    for case in recorded:
        mine = by_name.get(case["name"])
        if mine is None or mine["digest"] != case["digest"]:
            rows.append({"name": case["name"], "found": [("HARNESS", "case missing or changed since recording; record again")]})
            continue
        found = [(kind, f"step {index}: {detail}") for index, (one, other) in enumerate(zip(case["steps"], mine["steps"], strict=True)) for kind, detail in compare_step(one, other)]
        rows.append({"name": case["name"], "found": found})
    return rows


def report(rows, accepted, as_json=False):
    diffs = [row for row in rows if row["found"]]

    def accepted_pattern(kind, detail):
        path = detail.split(": ", 1)[-1].partition(": live=")[0]
        return any(fnmatch.fnmatchcase(path, pattern) for pattern in accepted.get("patterns", {}).get(kind, {}))

    def allowed(row):
        return row["name"] in accepted["cases"] or all(kind in accepted["classes"] or accepted_pattern(kind, detail) for kind, detail in row["found"])

    unexpected = [row for row in diffs if not allowed(row)]
    stale = sorted(set(accepted["cases"]) - {row["name"] for row in diffs})
    by_class = {}
    for row in unexpected:
        for kind, detail in row["found"]:
            by_class.setdefault(kind, []).append((row["name"], detail))
    if as_json:
        json.dump({"total": len(rows), "same": len(rows) - len(diffs), "accepted": len(diffs) - len(unexpected), "unexpected": by_class, "stale": stale}, sys.stdout, indent=1, ensure_ascii=False)
        return bool(unexpected)
    print(f"{len(rows)} cases, {len(rows) - len(diffs)} same, {len(diffs) - len(unexpected)} accepted, {len(unexpected)} unexpected")
    for kind in ("STATUS", "ENVELOPE", "SHAPE", "VALUE", "COUNT", "MESSAGE", "GAP", "HARNESS"):
        if kind in by_class:
            print(f"\n== {kind} ({len(by_class[kind])})")
            for name, detail in by_class[kind]:
                print(f"- {name}: {detail}")
    if stale:
        print(f"\naccepted but now matching live (remove from {ACCEPTED.name}): {', '.join(stale)}")
    return bool(unexpected)


def plan(cases):
    steps = 0
    for case in cases:
        names = []
        for step in case["steps"]:
            document = parse(step["query"])
            for definition in document.definitions:
                if isinstance(definition, OperationDefinitionNode):
                    names += [f"{definition.operation.value}:{field.name.value}" for field in definition.selection_set.selections if isinstance(field, FieldNode)]
        steps += len(case["steps"])
        print(f"{case['name']}: {' '.join(names)}")
    print(f"{len(cases)} cases, {steps} steps; at most {steps + 2} corpus and preflight requests plus one delete per created issue and two cleanup searches")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--record", type=Path, metavar="PATH", help="run the corpus against the scratch Linear workspace and write the fixture")
    mode.add_argument("--compare", type=Path, metavar="PATH", help="run the corpus against the in-process fake and diff it against the fixture")
    mode.add_argument("--plan", action="store_true", help="print the case and operation names without sending anything")
    parser.add_argument("--env", type=Path, default=ENV, help="file with a LINEAR_SCRATCH_API_KEY=... line")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    cases = json.loads(CASES.read_text())
    if args.plan:
        plan(cases)
    elif args.record:
        try:
            record(args.record, args.env, cases)
        except Unsafe as refused:
            raise SystemExit(f"aborted: {refused}") from None
    else:
        recorded = json.loads(args.compare.read_text())["cases"]
        sys.exit(int(report(compare(recorded, against_fake(cases)), json.loads(ACCEPTED.read_text()), args.json)))


if __name__ == "__main__":
    main()
