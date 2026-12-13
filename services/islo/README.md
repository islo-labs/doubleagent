# Islo

A standalone Islo fake on the [Python service SDK](../../docs/python-sdk.md), preserving
the eval fake's factories, lines, line runs, jobs, tenant chat, agents and status APIs.
The [route reference](docs/islo.md) describes the supported requests and fidelity limits.

From the DoubleAgent repository root, with `uv` and Python 3.12 or newer:

```sh
doubleagent start --local services/islo --port 8080
```

Or, from this directory, launch the plain HTTP server directly:

```sh
uv run --python 3.12 python server/main.py --port 8080
```

Seed an Islo world directly, without a combined-service envelope:

```sh
curl -s http://localhost:8080/_doubleagent/seed \
  -H 'Content-Type: application/json' --data-binary @fixtures/example.json
```

The response contains a fresh `run_id` and `run_token`. Send the token in
`X-Doubleagent-Run-Token` on every vendor request, including the key exchange:

```sh
# Set RUN_TOKEN to the returned run_token.
curl -s http://localhost:8080/auth/token \
  -H "X-Doubleagent-Run-Token: $RUN_TOKEN" -H 'Content-Type: application/json' \
  --data "{\"access_key\":\"$RUN_TOKEN\"}"

# Set SESSION_TOKEN to the returned session_token.
curl -s http://localhost:8080/factories \
  -H "X-Doubleagent-Run-Token: $RUN_TOKEN" \
  -H "Authorization: Bearer $SESSION_TOKEN"
```

The gateway selects the Islo upstream by host and supplies the configured run header.
The CLI uses `ISLO_CONTROL_URL` for that gateway URL and `ISLO_API_KEY` for the seeded
access key. `/auth/token` exchanges that key for the same cacheable session JWT as the
eval fake. Subsequent requests accept the session JWT or raw run token as the bearer
(or Basic password). Authentication stays inside the selected run: a valid JWT cannot
rescue a missing/invalid gateway header or authenticate a different run. The service
never routes by credential, host, or claimed prefix. `Host` and `X-Original-Host` do
not change dispatch. Existing `/factories`, `/job-runs`, `/compute-events`,
`/integrations`, `/tenants`, `/sandboxes` and `/auth/token` paths work directly, with
no mount prefix. Unknown paths anywhere return the same unsupported 404.

After SDK run authentication, requests carrying the Islo canonical or verifier
original-host claim retain canonical API/compute URLs in responses. In particular,
`GET /tenants/regions` advertises `https://api.islo.dev` and `wss://api.islo.dev`,
so subsequent compute requests traverse the inspected gateway route. Local
responses without that context retain the explicit `--base-url` rewrite.

The [service protocol](../../docs/service-protocol.md) specifies control authentication
and run lifecycle. Local control endpoints are open by default. Hosted startup requires
`DA_CONTROL_TOKEN` and an explicit public origin:

```sh
# Supply DA_CONTROL_TOKEN through the deployment environment.
uv run --python 3.12 python server/main.py --hosted --base-url https://islo.example.test
```

Send `X-Doubleagent-Control-Token` on all hosted control requests, including health.
`--run-token-header` / `DA_RUN_TOKEN_HEADER` configures the gateway run header.
`--base-url` rewrites fake-owned API and websocket URLs to the public origin.
`POST /_doubleagent/reset` with `{"run_id":"<returned ID>"}` revokes that run and its
sessions without affecting other runs. There is no `/calls` endpoint; gateway spans
own request evidence. TLS belongs to the gateway.

## Fixtures and migration

`fixtures/example.json` is the frozen synthetic service-test world built by
`doubleagent/tests/islo_world.py:build()` in `islo-evals` at
`3fd881f50cefa621c5fd5baa5da7e4720a23ef96`. It contains only invented Acme data.
`islo/fixtures.py` loads it for local checks; it does not build worlds from a dataset.
The dataset builder, item/real-dataset/builder integration tests and eval fake remain
in `islo-evals` until the runner-switch ticket. The service imports neither the eval
runner nor `delegator-eval`.

Handler requests and response expectations are preserved. The SDK now owns locks,
world copies, rollback and HTTP control/run authentication. Two per-run counters
replace the old call history for deterministic write IDs/times and job-watch polling.
They count failed attempts too, as the eval fake did. The SDK's missing/invalid run
header returns its protocol 401; vendor auth failures within a selected run retain
Islo's error envelope. The SDK route registry matches the most specific path first.
Combined-service claims, shared seed envelopes and call-log protocol tests remain
with the old eval server. Moved behavior tests use check-only observation to preserve
their existing metadata assertions; it adds no service API.

`islo/shapes.json` retains the recorded CLI skeletons. Refresh/check them explicitly
from a recordings directory (the script does not read or import an eval checkout):

```sh
uv run --frozen python scripts/sync_islo_shapes.py --check --recorded /path/to/recorded/shapes
uv run --frozen python scripts/sync_islo_shapes.py --write --recorded /path/to/recorded/shapes
```

## Checks

From this directory:

```sh
uv run --frozen --python 3.12 pytest -q
uv run --frozen ruff check islo scripts tests server contract
uv run --frozen ruff format --check islo scripts tests server contract
```

`service.yaml` runs the offline tests through `doubleagent contract islo`. The external
protocol scenario uses `DOUBLEAGENT_ISLO_URL` when supplied. If port 18080 is occupied,
start with `doubleagent start --local services/islo --port 18739`, then run
`DOUBLEAGENT_ISLO_URL=http://localhost:18739 uv run --frozen pytest -q` here.

## Check the real Islo CLI

```sh
ISLO_BIN=/path/to/islo OUT=/tmp/islo-cli-check scripts/islo_cli_check/run.sh
# Or set ISLO_CLI=/path/to/islo-cli to build that checkout first.
DA_CONTRACT_TARGET=fake ISLO_BIN=/path/to/islo uv run --frozen pytest contract/islo_chat -q
```

The sweep retains the 74 original CLI commands, including all 25 factory-plane
routes, job watch, all status forms, question errors and unknown paths inside/outside
the former claims. It also checks a session JWT supplied directly as `ISLO_API_KEY`.
The CLI uses a private home and a loopback gateway injector; no live service or model
is called. `kinds.json` freezes the eval read-guard expectations for these command
cases. Request observation exists only in `scripts/testing.py` and is written beside
the CLI results for debugging. Dataset item dry runs stay in the eval integrations.
The chat contracts retain their scenario bodies and expected replies, adapting only
imports and the fake lifecycle/HTTP transport. Their existing optional real target
still requires explicit scratch-write approval; this migration uses only `fake`.

Existing fidelity limits remain: no Manager/model execution, real compute, asynchronous
workflow progression, conversation/knowledge API, permissions model or newest list
API-version envelope. Time stays frozen; unsupported methods return 404 rather than
live FastAPI's 405. A tenant chat is read by `islo api` because the current CLI's line
run struct requires a line. See the route reference for question/ask and polling details.
