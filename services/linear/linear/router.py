"""Execute a deliberately small, grounded Linear GraphQL schema over one run."""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from doubleagent_sdk import Gap, Reply
from graphql import GraphQLError, OperationType, build_schema, execute_sync, get_named_type, get_operation_ast, parse, validate
from graphql.execution import ExecutionContext
from graphql.execution.values import get_variable_values

from linear.errors import CURSOR, HTTP, NO_BODY, UUID, LinearError, bad_request, check_paging, failure, invalid, located, rejected, unavailable

LIVE_NAMES = Path(__file__).with_name("live_names.json")
REJECTED_NAMES = (
    (re.compile(r"Cannot query field '(\w+)' on type '(\w+)'"), lambda field, owner: (owner, field)),
    (re.compile(r"Unknown argument '(\w+)' on field '(\w+)\.(\w+)'"), lambda arg, owner, field: (owner, field, arg)),
    (re.compile(r"Unknown type '(\w+)'"), lambda name: (name,)),
    (re.compile(r"Field '(\w+)' is not defined by type '(\w+)'"), lambda field, owner: (owner, field)),
)
# Live id comparators accept nil and max UUIDs of any version; issue ids only versions 1 to 5.
IS_UUID = re.compile(UUID % 8 + r"|0{8}-0{4}-0{4}-0{4}-0{12}|f{8}-f{4}-f{4}-f{4}-f{12}", re.IGNORECASE)
IS_ISSUE = re.compile(UUID % 5 + r"|[a-z0-9]{1,7}-(0|[1-9][0-9]{0,8})", re.IGNORECASE)
ID_RULES = {
    "IssueIDComparator": (IS_ISSUE, {"isUUIDOrIssueIdentifier": 'eq must be either a valid UUID or issue identifier (e.g. "TEAM-123")'}, 2),
    "IDComparator": (IS_UUID, {"isUuid": "eq must be a UUID"}, 1),
}


class IdInput(NamedTuple):
    pattern: re.Pattern
    constraint: str
    text: str
    unknown: tuple[str, str] | None = None


UUID_INPUT = IdInput(IS_UUID, "isUuid", "{} must be a UUID")
ISSUE_INPUT = IdInput(IS_ISSUE, "customValidation", "{} must be a valid UUID or issue identifier (e.g., 'LIN-123')")
WRITE_IDS = {
    "issueCreate": {"teamId": UUID_INPUT, "parentId": ISSUE_INPUT, "stateId": UUID_INPUT},
    "issueUpdate": {"stateId": UUID_INPUT},
    "commentCreate": {"issueId": ISSUE_INPUT._replace(unknown=("issue not found", "Issue '{}' not found.")), "parentId": UUID_INPUT},
}
WRITE_VALIDATION_ORDER = {
    "issueCreate": ("title", "parentId", "teamId", "stateId"),
    "issueUpdate": ("stateId",),
    "commentCreate": ("bodyData", "issueId", "parentId"),
}
COMMENT_PARENT_FIELDS = ("issueId", "projectUpdateId", "initiativeUpdateId", "postId", "documentContentId", "projectId", "initiativeId", "customerSignalId")
# Live resolves query roots concurrently and answers with the failure of the lowest rank.
LATENESS = {"Argument Validation Error": 0, "Entity not found: Issue": 2, "Entity not found: Team": 3}
MAX_NUMBER = 2147483647
NIL = "00000000-0000-0000-0000-000000000000"
SPELLED = {"&": "and", "$": "dollar", "%": "percent"}


def slug(title):
    folded = "".join(character for character in unicodedata.normalize("NFKD", title.casefold()) if not unicodedata.combining(character))
    spelled = re.sub(r"[-_—–]", " ", re.sub(r"[&$%]", lambda match: SPELLED[match[0]], folded))
    cleaned = "".join(character for character in spelled if character.isalnum() or character.isspace())
    words = re.sub(r"\s+", "-", cleaned.strip()).lower()
    if len(words) <= 70:
        return words
    head = words[:71]
    return head[: head.rfind("-")] if "-" in head else words[:70]


def plain(value):
    """graphql-core makes every Float a float; live writes 1, not 1.0."""
    if isinstance(value, dict):
        return {key: plain(nested) for key, nested in value.items()}
    if isinstance(value, list):
        return [plain(nested) for nested in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def violations(value, kind):
    found = []
    for name, nested in value.items():
        field = get_named_type(kind.fields[name].type)
        failure = {"target": value, "value": nested, "property": name, "children": []}
        eq = nested.get("eq") if isinstance(nested, dict) else None
        if isinstance(nested, list):
            failure["children"] = [{"target": nested, "value": part, "property": str(index), "children": below} for index, part in enumerate(nested) if (below := violations(part, field))]
        elif field.name == "NumberComparator" and eq is not None:
            if not isinstance(eq, int) or eq < 1:
                failure["constraints"] = {"isPositiveIntegerComparator": "number comparisons must use positive integers."}
            elif eq > MAX_NUMBER:
                failure["children"] = [{"target": nested, "value": eq, "property": "eq", "children": [], "constraints": {"max": f"eq must not be greater than {MAX_NUMBER}"}}]
        elif field.name in ID_RULES and eq is not None:
            pattern, constraints, times = ID_RULES[field.name]
            if not pattern.fullmatch(eq):
                failure["children"] = [{"target": nested, "value": eq, "property": "eq", "children": [], "constraints": constraints} for _ in range(times)]
        elif isinstance(nested, dict) and field.name.endswith("Filter"):
            failure["children"] = violations(nested, field)
        if failure["children"] or "constraints" in failure:
            found.append(failure)
    return found


@lru_cache(maxsize=1)
def schema():
    return build_schema(Path(__file__).with_name("schema.graphql").read_text())


@lru_cache(maxsize=1)
def live_names():
    return json.loads(LIVE_NAMES.read_text())


def live_serves(message):
    for pattern, path in REJECTED_NAMES:
        if match := pattern.search(message):
            *owners, name = path(*match.groups())
            node = live_names()
            for owner in owners:
                node = node.get(owner, {})
            return name in node
    return False


class Concurrent(ExecutionContext):
    def execute_fields(self, parent_type, source_value, path, fields):
        if path is not None:
            return super().execute_fields(parent_type, source_value, path, fields)
        results, failures, absorbed = {}, [], []
        for key, nodes in fields.items():
            error_count = len(self.errors)
            try:
                results.update(super().execute_fields(parent_type, source_value, path, {key: nodes}))
            except GraphQLError as error:
                failures.append(error)
            absorbed.extend(self.errors[error_count:])
            del self.errors[error_count:]
        if failures:
            raise min(failures, key=lambda error: LATENESS.get(error.message, 1))
        self.errors.extend(absorbed)
        return results


class Router:
    def __init__(self, state):
        self.state = state

    def page(self, collection, rows, args):
        check_paging(args)
        first, after = args.get("first") or 50, args.get("after")
        order = self.state.order
        rows = sorted(rows, key=order, reverse=True)
        if after is not None:
            cursor = self.state.get(collection, after)
            if cursor is None:
                raise LinearError("cursor not found", f"Could not find cursor '{after.lower()}'.")
            rows = [row for row in rows if order(row) < order(cursor)]
        selected = rows[:first]
        return {
            "nodes": selected,
            "pageInfo": {
                "hasNextPage": first < len(rows),
                "hasPreviousPage": False,
                "startCursor": selected[0]["id"] if selected else None,
                "endCursor": selected[-1]["id"] if selected else None,
            },
        }

    def matches(self, row, filters, identify=None):
        state = self.state
        for key, value in (filters or {}).items():
            if value is None:
                continue
            if key in ("and", "or"):
                matched = [self.matches(row, part, identify) for part in value if any(nested not in (None, []) for nested in part.values())]
                if matched and not (all(matched) if key == "and" else any(matched)):
                    return False
            elif key in ("team", "state"):
                collection = "teams" if key == "team" else "states"
                if not self.matches(state.get(collection, row[key + "Id"]), value):
                    return False
            elif key == "id" and "eq" in value:
                expected = value["eq"].lower() if isinstance(value["eq"], str) else value["eq"]
                if expected not in (row["id"], identify(row).lower() if identify else row["id"]):
                    return False
            else:
                actual = row.get(key)
                for comparator, expected in value.items():
                    if comparator == "eq" and actual != expected:
                        return False
                    if comparator == "contains" and expected is not None and (actual is None or expected not in actual):
                        return False
        return True

    def resolve(self, obj, info, **args):
        state, name, kind = self.state, info.field_name, info.parent_type.name
        if kind == "Query":
            if name == "issue":
                return state.issue(args["id"])
            if name == "issues":
                filters = plain(args.pop("filter", None))
                check_paging(args)
                if filters and (failures := violations(filters, schema().type_map["IssueFilter"])):
                    raise invalid(failures)
                rows = [row for row in state.world["issues"] if self.matches(row, filters, state.identifier)]
                return self.page("issues", rows, args)
            if name == "team":
                return state.lookup("teams", "Team", args["id"], lambda team: team["key"])
            if name == "teams":
                return self.page("teams", state.world["teams"], args)
            if name == "viewer":
                return state.get("users", state.world["viewerId"])
        if kind == "Mutation":
            return self.mutate(name, **args)
        if kind == "Issue":
            if name == "identifier":
                return state.identifier(obj)
            if name == "url":
                return self.url(obj)
            if name in ("team", "state", "creator", "assignee", "project", "parent"):
                collection = {"team": "teams", "state": "states", "creator": "users", "assignee": "users", "project": "projects", "parent": "issues"}[name]
                return state.get(collection, obj.get(name + "Id"))
            if name == "comments":
                return self.page("comments", [row for row in state.world["comments"] if row["issueId"] == obj["id"]], args)
            if name == "labels":
                return self.page("labels", [row for row in state.world["labels"] if row["id"] in obj.get("labelIds", [])], args)
        if kind == "Team" and name == "states":
            return self.page("states", [row for row in state.world["states"] if row["teamId"] == obj["id"]], args)
        if kind == "Comment":
            if name in ("issue", "user", "parent"):
                return state.get({"issue": "issues", "user": "users", "parent": "comments"}[name], obj.get(name + "Id"))
            if name == "url":
                return f"{self.url(state.get('issues', obj['issueId']))}#comment-{obj['id'][:8]}"
        return obj.get(name) if isinstance(obj, dict) else None

    def url(self, issue):
        state = self.state
        return f"{state.base_url}/{state.world.get('urlKey', 'acme')}/issue/{state.identifier(issue)}/{slug(issue['title'])}"

    def mutate(self, name, input, id=None):
        state = self.state
        values = plain(input)
        rules = WRITE_IDS.get(name, {})
        if name == "commentCreate" and "issueId" not in values:
            failures = [
                {
                    "target": values,
                    "property": field,
                    "children": [],
                    "constraints": {"isDefined": f"Exactly one of {', '.join(other for other in COMMENT_PARENT_FIELDS if other != field)} or {field} must be defined."},
                }
                for field in COMMENT_PARENT_FIELDS
            ]
            raise invalid(failures)
        failures = []
        for field in WRITE_VALIDATION_ORDER.get(name, ()):
            value = values.get(field)
            if field == "title" and value == "":
                constraints = {
                    "minLength": "title must be longer than or equal to 1 characters",
                    "isNotEmpty": "title should not be empty",
                }
            elif name == "issueUpdate" and field == "stateId" and field in values and value is None:
                constraints = {"isDefined": "stateId should not be null"}
            elif field == "bodyData" and "body" not in values:
                constraints = {"isDefined": "Exactly one of body or bodyData must be defined."}
            elif (rule := rules.get(field)) and isinstance(value, str) and not rule.pattern.fullmatch(value):
                constraints = {rule.constraint: rule.text.format(field)}
            else:
                continue
            failure = {"target": values, "property": field, "children": [], "constraints": constraints}
            if field != "bodyData":
                failure["value"] = value
            failures.append(failure)
        if failures:
            raise invalid(failures, first_constraint=failures[0]["property"] == "title")
        if name == "issueCreate":
            team = state.need("teams", values["teamId"], "Team")
            if not isinstance(values.get("title"), str) or not values["title"].strip():
                raise LinearError("invalid issue title", "Title cannot be an empty string after trimming.")
            values["title"] = re.sub(r"[ \t\n\f\v]+", " ", values["title"].strip())
            if isinstance(values.get("description"), str):
                values["description"] = values["description"].strip() if values["description"] else None
            state_id = team["defaultStateId"] if values.get("stateId") is None else values["stateId"]
            if state_id == NIL:
                raise LinearError("Received non-uuid id", "stateId contained a non-uuid identifier.")
            number = state.issue_number(team["id"])
            state_row = self.check_state(state_id, team["id"])
            if values.get("parentId") is not None:
                values["parentId"] = self.issue_input(rules["parentId"], values["parentId"], "parentId")
            row = {
                **values,
                "id": state.uid(),
                "teamId": team["id"],
                "stateId": state_row["id"],
                "number": number,
                "creatorId": state.world["viewerId"],
                "createdAt": state.world["now"],
                "updatedAt": state.world["now"],
            }
            state.world["issues"].append(row)
            payload = {"success": True, "issue": row}
        elif name == "issueUpdate":
            row = state.issue(id)
            if "stateId" in values:
                values["stateId"] = self.check_state(values["stateId"], row["teamId"])["id"]
                row.update(values, updatedAt=state.world["now"])
            payload = {"success": True, "issue": row}
        elif name == "commentCreate":
            values["issueId"] = self.issue_input(rules["issueId"], values.get("issueId"))
            if not isinstance(values.get("body"), str):
                raise LinearError("invalid comment body", "Could not parse the comment's body.")
            if values.get("parentId") is not None:
                parent = state.need("comments", values["parentId"], "Comment")
                if parent["issueId"] != values["issueId"]:
                    raise LinearError("incorrect parent", "Parent comment needs to be associated with the same issue.")
                if parent.get("parentId"):
                    raise LinearError(
                        "incorrect parent",
                        "Parent comment must be a top level comment. When creating a reply the `parentId` should be set to the same value as the comment you're replying to.",
                    )
                values["parentId"] = parent["id"]
            row = {**values, "id": state.uid(), "userId": state.world["viewerId"], "createdAt": state.world["now"], "updatedAt": state.world["now"]}
            state.world["comments"].append(row)
            payload = {"success": True, "comment": row}
        else:
            raise Gap(f"Unsupported mutation {name}")
        state.effect_for(name, row)
        state.world["lastSyncId"] += 1
        return {**payload, "lastSyncId": state.world["lastSyncId"]}

    def issue_input(self, rule, key, unavailable_field=None):
        if key is None:
            raise LinearError(
                "missing parent entity",
                "Comment must be associated with an issue, project, project update, initiative, initiative update, document content, or post.",
            )
        try:
            return self.state.issue(key)["id"]
        except LinearError:
            if unavailable_field:
                raise unavailable(unavailable_field) from None
            if rule.unknown is None or CURSOR.fullmatch(key):
                raise
            message, user_message = rule.unknown
            raise LinearError(message, user_message.format(key)) from None

    def check_state(self, uid, team_id):
        state = self.state.get("states", uid)
        if state is None:
            raise unavailable("stateId")
        if state["teamId"] != team_id:
            raise LinearError("Workflow state must belong to the issue's team")
        return state


def serve(state, body):
    if not body:
        return bad_request(NO_BODY)
    query, variables, name = body.get("query"), body.get("variables"), body.get("operationName")
    if query is not None and not isinstance(query, str):
        return bad_request("GraphQL queries must be strings.")
    if isinstance(variables, str):
        try:
            variables = json.loads(variables)
        except ValueError:
            return bad_request("`variables` in a POST body should be provided as an object, not a recursively JSON-encoded string.")
    if variables is not None and not isinstance(variables, dict):
        return bad_request("`variables` in a POST body must be an object if provided.")
    if name is not None and not isinstance(name, str):
        return bad_request("`operationName` in a POST body must be a string if provided.")
    if not query:
        return rejected(failure("GraphQL operations must contain a non-empty `query` or a `persistedQuery` extension.", "INVALID_INPUT", "invalid input", http=HTTP))
    try:
        document = parse(query)
    except GraphQLError as exc:
        return rejected(located(exc, "GRAPHQL_PARSE_FAILED", http=HTTP))
    operation = get_operation_ast(document, name)
    state.write = operation is not None and operation.operation == OperationType.MUTATION
    errors = validate(schema(), document)
    if errors:
        return refuse(state, errors, "GRAPHQL_VALIDATION_FAILED", http=HTTP)
    if operation is None:
        shown = f"The operation '{name}' does not exist on the query." if name else "The operation does not exist on the query."
        return rejected(failure("operation does not exist", "INPUT_ERROR", "invalid input", statusCode=400, userPresentableMessage=shown, http={"status": 400}))
    coerced = get_variable_values(schema(), operation.variable_definitions, variables or {})
    if isinstance(coerced, list):
        return refuse(state, coerced, "BAD_USER_INPUT")
    result = execute_sync(schema(), document, variable_values=variables, operation_name=name, field_resolver=Router(state).resolve, execution_context_class=Concurrent)
    data = {"data": None if state.write and result.errors else plain(result.data)}
    if result.errors:
        state.gaps.extend(error.message for error in result.errors if isinstance(error.original_error, Gap))
        data["errors"] = [error.formatted for error in result.errors]
    return Reply(404 if state.gaps else 200, data)


def refuse(state, errors, code, **extensions):
    lacking = [error for error in errors if not live_serves(error.message)]
    if lacking:
        return rejected(*(located(error, code, **extensions) for error in lacking))
    state.gaps.extend(error.message for error in errors)
    return Reply(404, {"data": None, "errors": [error.formatted for error in errors]})
