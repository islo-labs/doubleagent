"""Standalone Linear GraphQL API on the shared service SDK."""

import json

from doubleagent_sdk import Gap, Reply, Service
from doubleagent_sdk.core import json_body

from linear import router
from linear.errors import NO_BODY, bad_request, envelope
from linear.run import LinearRun, validate

SIMPLE_MEDIA = {"", "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"}
PREFLIGHT = ("x-apollo-operation-name", "apollo-require-preflight")
CSRF = (
    "This operation has been blocked as a potential Cross-Site Request Forgery (CSRF). Please either specify a 'content-type' header "
    "(with a type that is not one of application/x-www-form-urlencoded, multipart/form-data, text/plain) or provide a non-empty value "
    "for one of the following headers: x-apollo-operation-name, apollo-require-preflight\n"
)


def batched(data):
    try:
        return isinstance(json.loads(data), list)
    except ValueError:
        return False


class Linear(Service):
    name = "linear"

    def __init__(self):
        super().__init__()
        self.route("POST", "/graphql")(self.graphql)

    def validate(self, world):
        validate(world)

    def seed(self, run):
        run.linear = LinearRun(run)

    def handle(self, run, request):
        if request.method != "POST" or request.path != "/graphql":
            raise Gap("Linear supports POST /graphql only")
        return super().handle(run, request)

    def graphql(self, run, request, params):
        # Single vendor upstream: Host and X-Original-Host do not select a service.
        run.linear.begin()
        return self.serve(run.linear, request)

    def serve(self, state, request):
        state.route = "/graphql"
        media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media in SIMPLE_MEDIA and not any(request.headers.get(name) for name in PREFLIGHT):
            return bad_request(CSRF)
        if media != "application/json":
            return bad_request(NO_BODY)
        if batched(request.body):
            return bad_request("Operation batching disabled.")
        state.body = json_body(request.body)
        return router.serve(state, state.body)

    def ok(self, state, reply):
        return reply.status < 400 and not reply.data.get("errors")

    def error(self, exc, request):
        return Reply(404 if isinstance(exc, Gap) else exc.status, envelope(str(exc), "UNSUPPORTED" if isinstance(exc, Gap) else "INPUT_ERROR"))
