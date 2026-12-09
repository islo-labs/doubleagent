"""Run one GraphQL request: parse, validate, then resolve against the run's world."""

from __future__ import annotations

from graphql import GraphQLError, execute_sync, parse, specified_rules, validate
from graphql.validation.rules.overlapping_fields_can_be_merged import OverlappingFieldsCanBeMergedRule

from doubleagent.github.graphql.fields import Fields
from doubleagent.github.graphql.lookup import Lookup
from doubleagent.github.graphql.mutations import Mutations
from doubleagent.github.graphql.schema import schema
from doubleagent.store import BadRequest, Reply


class Executor(Lookup, Fields, Mutations):
    """One request's resolver over a run's objects; the behaviour lives in the three mixins."""

    def __init__(self, run):
        self.run = run


def serve(run, body):
    query = body.get("query")
    if not isinstance(query, str):
        raise BadRequest("GraphQL query must be a string", status=400)
    variables = body.get("variables")
    if variables is not None and not isinstance(variables, dict):
        raise BadRequest("GraphQL variables must be an object", status=400)
    executor = Executor(run)
    try:
        document = parse(query)
    except GraphQLError as error:
        return Reply(data={"data": None, "errors": [error.formatted]})
    # GitHub accepts gh's mutually exclusive User.name / Team.name selections,
    # although their nullability differs in the published schema.
    rules = [rule for rule in specified_rules if rule is not OverlappingFieldsCanBeMergedRule]
    errors = validate(schema(), document, rules=rules)
    if errors:
        return Reply(data={"data": None, "errors": [error.formatted for error in errors]})
    result = execute_sync(
        schema(), document, variable_values=variables, operation_name=body.get("operationName"), field_resolver=executor.resolve, type_resolver=lambda value, info, abstract: value.get("__typename")
    )
    data = {"data": result.data}
    if result.errors:
        data["errors"] = [error.formatted for error in result.errors]
    return Reply(data=data)
