"""Linear's GraphQL error envelope, grounded with read-only probes."""

import re

from doubleagent_sdk import Reply
from graphql import GraphQLError

# Live validates ids with validator.js isUUID; cursors accept only versions 1 to 5.
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[1-%d][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
CURSOR = re.compile(UUID % 5, re.IGNORECASE)


class LinearError(GraphQLError):
    def __init__(self, message, user_message=None, **extra):
        extensions = {"type": "invalid input", "code": "INPUT_ERROR", "statusCode": 400, "userError": True}
        if user_message:
            extensions["userPresentableMessage"] = user_message
        extensions.update(extra)
        super().__init__(message, extensions=extensions)


def missing(kind):
    return LinearError(f"Entity not found: {kind}", f"Could not find referenced {kind}.")


def unavailable(field):
    return LinearError(
        f"Entity not found in validateAccess: {field}",
        "An item needed to save your changes is unavailable.",
        meta={},
    )


def check_paging(args):
    target = {name: args[name] for name in ("after", "first") if name in args}
    first, after = args.get("first"), args.get("after")
    failures = []
    if after is not None:
        constraints = {}
        if "first" not in args:
            constraints["CannotUseWithoutAny"] = "after cannot be used without at least one of first."
        if not CURSOR.fullmatch(after):
            constraints["customValidation"] = "after is not a valid pagination cursor identifier"
        if constraints:
            failures.append(("after", constraints))
    if first is not None and first < 1:
        failures.append(("first", {"min": "first must not be less than 1"}))
    elif first is not None and first > 250:
        failures.append(("first", {"max": "first must not be greater than 250"}))
    if failures:
        raise invalid([{"target": target, "value": target[name], "property": name, "children": [], "constraints": constraints} for name, constraints in failures])


def invalid(failures, first_constraint=False):
    extensions = {"type": "invalid input", "code": "INVALID_INPUT", "userError": True, "validationErrors": failures}
    if "constraints" in failures[0]:
        constraints = failures[0]["constraints"]
        shown = list(constraints.values())[0 if first_constraint else -1]
        extensions["userPresentableMessage"] = shown if shown.endswith(".") else shown + "."
    return GraphQLError("Argument Validation Error", extensions=extensions)


HTTP = {"status": 400, "headers": {}}
NO_BODY = "POST body missing, invalid Content-Type, or JSON object has no keys."
# graphql-core quotes names with ', graphql-js (live Linear) with ".
QUOTED = re.compile(r"'([^'\n]*)'")


def failure(message, code, kind="graphql error", **extensions):
    return {"message": message, "extensions": {"code": code, "type": kind, "userError": True, **extensions}}


def located(error, code, **extensions):
    return {**error.formatted, **failure(QUOTED.sub(r'"\1"', error.message), code, **extensions)}


def bad_request(message):
    return rejected(failure(message, "BAD_REQUEST", http=HTTP))


def rejected(*errors):
    return Reply(400, {"errors": list(errors)})


def envelope(message, code="INPUT_ERROR"):
    return {"data": None, "errors": [{"message": message, "extensions": {"code": code}}]}
