# Linear

A standalone, run-isolated Linear GraphQL fake on the [Python service SDK](../../docs/python-sdk.md).
It preserves the eval fake's schema, resolver behavior, frozen clock, deterministic IDs,
validation, and atomic GraphQL writes. The gateway selects this upstream; it has no host
claims or dependency on the GitHub or Islo fakes.

From the DoubleAgent repository root, with `uv` and Python 3.12 or newer:

```sh
doubleagent start --local services/linear --port 8080
```

The service starts over plain HTTP at `http://localhost:8080`. `uv` installs the
service and the repository's SDK automatically. Seed a **Linear world directly**:

```sh
curl -s http://localhost:8080/_doubleagent/seed \
  -H 'Content-Type: application/json' --data-binary @services/linear/fixtures/example.json
```

The response contains a fresh `run_id` and `run_token`. Send that token in
`X-Doubleagent-Run-Token` on `POST /graphql`. For example, with the returned value
in `RUN_TOKEN`:

```sh
curl -s http://localhost:8080/graphql \
  -H "X-Doubleagent-Run-Token: $RUN_TOKEN" \
  -H 'X-Original-Host: api.linear.app' -H 'Content-Type: application/json' \
  --data '{"query":"{ issue(id: \"ACME-1\") { id title state { name } } }"}'
```

`Host` names the local/share server. `X-Original-Host` is accepted as gateway context
and may be omitted by direct local clients. Vendor `Authorization` does not select a
run. Each seed has independent state and credentials; there is no combined seed or
shared token. Dispose of one run using `POST /_doubleagent/reset` with
`{"run_id":"<returned ID>"}`. Its old token is then invalid; other runs remain usable.

The [service protocol](../../docs/service-protocol.md) specifies control authentication
and the lifecycle. Local control endpoints are open by default. Launch the server
directly for hosted configuration:

```sh
cd services/linear
# Supply DA_CONTROL_TOKEN through the deployment environment.
uv run python server/main.py --hosted --base-url https://linear.example.test
```

Hosted mode requires `DA_CONTROL_TOKEN` and an explicit origin; send its value in
`X-Doubleagent-Control-Token` on all control requests, including health.
`--run-token-header` / `DA_RUN_TOKEN_HEADER` configures the gateway run header.
`--base-url` controls issue/comment URLs. TLS and routing belong to the gateway.

## Worlds and behavior

`fixtures/example.json` is a complete synthetic world; `linear/fixtures.py` builds it.
The existing eval helper `doubleagent/tests/linear_world.py` and dataset builder tests
remain in `islo-evals`. This service imports neither.

A world contains `id`, ISO timestamp `now`, `viewerId`, and the collections `teams`,
`users`, `projects`, `states`, `labels`, `issues`, `comments`. IDs are canonical UUIDs.
References must exist, states must belong to their issue's team, and parents must be
acyclic. Teams provide `key`, `name`, and `defaultStateId`; issues provide `number`,
`title`, `teamId`, and `stateId`. Optional `urlKey` defaults to `acme`. See the example
for related users, labels, projects and comments. Timestamps default to the world clock.

`linear/schema.graphql` defines the supported surface: `issue`, `issues`, `team`,
`teams`, `viewer`, and the `issueCreate`, `issueUpdate`, `commentCreate` mutations.
Reads include relations, filters and forward pagination. Issue lookups accept UUIDs
or identifiers. Unsupported live fields/inputs fail explicitly using the inventory in
`linear/live_names.json`; names absent on live produce Linear validation errors.
GraphQL execution errors retain their HTTP 200/error envelope; malformed documents
and variables produce HTTP 400. Any unsuccessful request rolls back its world,
including earlier writes in a multi-mutation document. Failed IDs and allocated issue
numbers remain consumed, as in the original fake.

The existing fidelity limits remain: no MCP, uploads, webhooks, deletes, project/user
root queries, other mutations/inputs, backward pagination, archive/permission model,
rate limits or real-time side effects. Timestamps stay frozen, UUIDs use version 5,
and the schema is deliberately reduced. Request-layer features such as persisted
queries, content encoding and non-JSON responses are omitted. Run authentication now
uses the SDK's HTTP 401 protocol response. There is no call-log endpoint; gateway
spans own request evidence.

## Checks and measurements

From this directory:

```sh
uv run --frozen pytest -q
uv run --frozen ruff check linear scripts tests server
uv run --frozen ruff format --check linear scripts tests server
uv run --frozen python -m scripts.linear_write_diff --compare scripts/linear_write_fixture.json
```

`service.yaml` runs the same tests through `doubleagent contract linear`. Its external
protocol scenario uses `DOUBLEAGENT_LINEAR_URL` when provided; other tests use private
SDK servers. On a Machine with port 18080 occupied by Restate, use `doubleagent start
--local services/linear --port 18738` and run the tests with
`DOUBLEAGENT_LINEAR_URL=http://localhost:18738` from this directory.

The moved GraphQL requests and expected replies are unchanged. Test harnesses use
plain HTTP, direct seeds and canonical run/control headers. Assertions for the old
combined host router and call log remain in evals; this service checks observable
state and curl read/write/read instead. All eval source/tests stay in place until the
runner-switch ticket, including dataset-built Linear world integration tests.

`fixtures/chat-replay.json` records the old eval fake's HTTP replies for three Linear
requests from `chat_eval.linear_world.replay` on chat dataset item `01-review-in-chat`,
with the existing synthetic Linear builder world attached. It covers read, workflow
update and read-back, and records the source commit. `tests/test_replay.py` sends the
same request log to this service and compares status and complete JSON responses.
This is a credential-free client replay; it does not invoke a model.

The read measurement tools are `scripts/linear_diff.py` and `linear_diff_names.py`;
the write tool is `linear_write_diff.py`, alongside their original JSON corpora,
recorded shapes and accepted differences. The read corpus explicitly accepts the SDK's
protocol authentication envelope for its unauthenticated case. Run them with `uv run python -m scripts.<name>`.
Live measurements are explicit opt-in operations; offline tests and corpus comparison
need no vendor credentials. The read tool uses `LINEAR_API_KEY`; the optional live
curl contracts use `LINEAR_GROUNDING_TOKEN` and `LINEAR_GROUNDING_ISSUE`. The copied
write recorder retains its scratch-workspace safety checks and explicit `--record`
mode; `--plan` sends nothing. This migration performed no live measurements or writes.
