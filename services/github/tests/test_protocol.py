"""Protocol-level behaviour: request decoding, validation errors, id allocation and call logging."""

import http.client
import json
from urllib.parse import urlparse

from test_core import request

from doubleagent.github.service import validation
from doubleagent.tests.helpers import call


def http_client(target):
    return http.client.HTTPConnection(target.hostname, target.port, timeout=5)


def test_graphql_mutations_are_logged_as_graphql_calls(run, http):
    query = 'mutation { addComment(input: {subjectId: "PR_107", body: "via graphql"}) { clientMutationId } }'
    assert request(http, "/api/graphql", run.token, {"query": query})[0] == 200
    assert run.calls[-1]["route"] == "/api/graphql" and run.calls[-1]["write"]


def test_chunked_request_bodies_are_decoded(run, http):
    target = urlparse(http)
    connection = http_client(target)
    connection.putrequest("POST", "/api/v3/repos/acme/widgets/issues/7/comments")
    connection.putheader("Authorization", "Bearer " + run.token)
    connection.putheader("Content-Type", "application/json")
    connection.putheader("Transfer-Encoding", "chunked")
    connection.endheaders()
    payload = json.dumps({"body": "sent in pieces"}).encode()
    for piece in (payload[:7], payload[7:]):
        connection.send(b"%x\r\n%s\r\n" % (len(piece), piece))
    connection.send(b"0\r\n\r\n")
    reply = connection.getresponse()
    assert reply.status == 201 and json.load(reply)["body"] == "sent in pieces"


def test_ids_are_never_reused_after_a_delete(run):
    first = call(run, "/releases", "POST", {"tag_name": "v4.0.0"}).data["id"]
    call(run, f"/releases/{first}", "DELETE")
    assert call(run, "/releases", "POST", {"tag_name": "v4.0.1"}).data["id"] > first
    comment = call(run, "/issues/2/comments", "POST", {"body": "a"}).data["id"]
    call(run, f"/issues/comments/{comment}", "DELETE")
    assert call(run, "/issues/2/comments", "POST", {"body": "b"}).data["id"] > comment


def test_validation_errors_carry_an_errors_array(run):
    body = validation("Validation Failed: label already_exists")
    assert body["message"] == "Validation Failed" and body["errors"] == [{"resource": "Label", "code": "already_exists", "field": "name"}]
    assert validation("Validation Failed: milestone title already_exists")["errors"][0] == {"resource": "Milestone", "code": "already_exists", "field": "title"}
    assert validation("Something else") == {"message": "Something else"}
