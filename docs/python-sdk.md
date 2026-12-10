# Write a Python fake

The [Python SDK](../sdk/python/README.md) implements the
[isolated-run service protocol](service-protocol.md). A fake supplies its
fixture schema and vendor handlers; the SDK supplies plain HTTP, independent
worlds, authentication, run locks and rollback. It serves one upstream and does
not route between services, terminate TLS or collect call logs.

## Start from a working template

Install `sdk/python` into a virtual environment and keep it activated when
running the Rust CLI, so its `python3` uses that environment:

```bash
python3 -m venv /tmp/da-sdk-env
. /tmp/da-sdk-env/bin/activate
pip install ./sdk/python
python3 -m doubleagent_sdk new ./services/my-fake --name my-fake
doubleagent start --local ./services/my-fake
```

The generator refuses to overwrite an existing destination. It creates
`service.yaml` with `runs: true`, `server/main.py`, an example fixture and
`contracts/test_protocol.py`. The manifest's run-header setting documents the
default; the SDK does not parse YAML. If changing it, configure the same name
using `--run-token-header` or `DA_RUN_TOKEN_HEADER` and in the gateway/harness.

Seed directly with fixture JSON; do not wrap it in a runner-specific envelope:

```bash
curl -s http://localhost:8080/_doubleagent/seed \
  -H 'Content-Type: application/json' \
  --data @services/my-fake/fixtures/example.json
# {"run_id":"...","run_token":"..."}

curl -s http://localhost:8080/items/example \
  -H 'X-Doubleagent-Run-Token: <run_token>'
```

Each seed validates a private copy and publishes a new run only after successful
initialization. An invalid seed cannot mutate an existing run. Vendor
Authorization and `X-Original-Host` are available to handlers as context; neither
selects the run. The default SDK ignores original-host context and never contacts
the real vendor.

## Model state and routes

Subclass `Service` to implement `validate(world)`, raising `BadRequest` for an
invalid fixture. Keep all mutable data, counters and fake sessions in
`run.world`. The SDK deep-copies both fixtures and transaction snapshots. Use
fixture time for deterministic APIs rather than reading the wall clock.

```python
from doubleagent_sdk import BadRequest, Gap, Reply, Service, serve

service = Service()
route = service.route

@route("GET", "/items/{key}")
def read(run, request, params):
    if params["key"] not in run.world["items"]:
        raise Gap("item missing from fixture")
    return Reply(data={"value": run.world["items"][params["key"]]})

if __name__ == "__main__":
    serve(service)
```

Each service has its own route registry. Literal segments win over `{name:int}`,
then `{name}`, then `{tail:path}`; ties compare the next segment, and identical
specificity keeps registration order. Parameters are URL-decoded strings.
Templates match whole segments and trailing slashes are ignored. Request fields
are `method`, `path`, `query` (lists of strings), lowercase `headers`, and raw
`body`; `request.json()` requires a JSON object.

Use `Reply(status, data, headers)` for JSON or byte responses. A missing route or
`Gap` returns 404; `BadRequest(message, status=422)` returns a rejected-request
error. Unsupported behavior must fail visibly. Override `Service.error` for the
vendor's error envelope. Unexpected handler failures return a generic 500.
For GitHub REST, `Service(github_rest=True)` accepts one leading `/api/v3` as
well as the unprefixed form. GraphQL and git paths stay service-specific.

## Transactions and private resources

Every request holds its run's lock, snapshots state, and restores it if a handler
raises, returns HTTP 4xx/5xx, or cannot serialize its response. This includes
GET handlers. Override `ok(run, reply)` for an API that reports a rejected write
inside HTTP 200, such as a GraphQL error envelope.

`snapshot(run)` and `restore(run, snapshot)` default to copying `run.world`.
If the fake owns other mutable resources, include them in those hooks: git refs,
for example, must roll back alongside the world. `seed(run)` initializes these
resources under the private `run.directory`, and `reset(run)` releases anything
outside it. Reset automatically removes that directory. Do not retain world
references in global variables or start background writes that bypass the lock.

`POST /_doubleagent/reset` with `{"run_id":"..."}` waits for the run's active
request, revokes its token and disposes its state. It is idempotent and preserves
every other run. Missing/invalid run IDs are errors, never a global clear.
Persistence, TTLs and resource-specific snapshot implementations are not supplied.

## Public URLs and hosted mode

`serve(service)` accepts `--host`, `--port` (also `PORT` or `DOUBLEAGENT_PORT`),
`--base-url`, `--run-token-header`, and `--hosted` (also `DA_HOSTED=true`).
`--base-url` must be an HTTP(S) origin. It defaults to the local listener origin;
handlers construct their own resource URLs from `run.base_url`. A service can
override `rewrite(data, base_url)` to rewrite only fake-owned fixture/API URLs,
preserving resource paths, query strings, fragments and external links.

For a hosted service, set a nonempty `DA_CONTROL_TOKEN` and pass the public
origin explicitly:

```bash
python3 services/my-fake/server/main.py --hosted --base-url https://fake.example.test
```

All `/_doubleagent/*` requests, including health and unknown paths, then require
`X-Doubleagent-Control-Token`. The SDK supports the dedicated control header;
there is no bearer alias. Run tokens and vendor Authorization cannot replace it.
Run-token headers are case-insensitive, configurable and validated; missing,
empty, duplicate, unknown and revoked tokens receive 401. Tokens are never put
in advertised URLs or SDK access logs.

`doubleagent start` can launch a hosted service for you and authenticates its own
health probes; see [Hosted launch](hosted-launch.md). The launcher passes its
settings through `DA_HOST`, `DA_BASE_URL`, `DA_HOSTED` and `DA_CONTROL_TOKEN`, which
the SDK reads when the matching flag is absent. The HTTP listener does not provide
TLS; deployment supplies it.

## Test protocol and vendor behavior

From the project containing `services/my-fake`, stop any manually started fake
and run `doubleagent contract my-fake`. The CLI starts the generated server,
sets `DOUBLEAGENT_MY-FAKE_URL`, runs its contracts and stops it. To test an
already-running hosted server, set that URL and `DA_CONTROL_TOKEN` in the test
environment and run `python3 -m unittest discover -s services/my-fake/contracts -v`.
Use `env 'DOUBLEAGENT_MY-FAKE_URL=http://localhost:8080' ...` to set a hyphenated
environment name from a shell, or choose an underscore in the service name.

The reusable `doubleagent_sdk.testing.ProtocolContract` mixin takes a `Client`,
fixture, read/write paths, successful write body and rejected write body.
It checks two-run isolation, rejected-write rollback, run-token rejection,
reset/revocation and the configured control-authentication mode. Override its
read/write assertions for vendor envelopes if necessary. Local contracts check
the optional unauthenticated control mode; run the same harness against a
control-protected instance to check wrong control tokens.

This protocol harness does not establish vendor fidelity. Following the eval
fake's [add-service workflow](https://github.com/islo-labs/islo-evals/blob/main/doubleagent/skills/doubleagent/references/add-service.md),
identify the real client and scenarios, ground response shapes against official
documentation and permitted real-service probes, then make the same client tests
pass against the fake. Read back writes, test validation failures, never silently
stub unsupported operations, and document omissions. Real-service credentials
are unnecessary for the SDK protocol tests.
