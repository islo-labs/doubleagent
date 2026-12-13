# DoubleAgent service protocol

This is the service-side contract for a fake API, including a user-written fake
that does not use a DoubleAgent SDK. **MUST** marks a requirement; **MAY** marks an
optional feature. This specification extends the existing health, reset and seed
interface. It specifies the target contract for run-capable services; publishing
it does not add run support to the current CLI or migrate the eval fakes.

## Required and optional parts

A service is a standalone HTTP server. Its vendor-facing routes implement the
API it fakes; its `/_doubleagent/*` routes are reserved for test control.

| Part | Requirement |
| --- | --- |
| `GET /_doubleagent/health` | Required for every service. |
| `POST /_doubleagent/seed` | Required; accepts service-specific JSON fixture data. |
| `POST /_doubleagent/reset` | Required; global unless `runs: true`. |
| Run isolation and configurable run-token header | Required only when opting into `runs: true`. |
| Separate control-token authentication | Optional for private local use; required when hosted. |
| `X-Original-Host` handling | Accept gateway requests as described below; a single-service fake can ignore its value. |
| Both GitHub REST path forms | Required for a fake serving GitHub REST, irrelevant to other APIs. |
| `--base-url` | Required if the service advertises URLs to its own fake resources. |
| Live import and webhooks | Optional; see their separate contracts. |

A minimal local fake can keep one in-memory state, implement the three control
routes, and serve its vendor API. It does not need an SDK, run registry, token
issuer, service router, TLS implementation, or call log. A service distributed
through the registry also supplies the existing `service.yaml` server command;
see [contributing](contributing.md). Unrelated existing metadata remains valid.

## Compatibility and global state

The new top-level manifest fields are:

```yaml
name: my-fake
runs: true
run_token_header: X-Doubleagent-Run-Token
server:
  command: ["python", "main.py"]
```

`runs` is an optional boolean, defaulting to `false` when absent. A service MUST
explicitly set `runs: true` before callers use the isolated lifecycle below.
`run_token_header` is optional and defaults to `X-Doubleagent-Run-Token` for a
run-capable service. It has no effect on a global service. These are service
capabilities/configuration, not declarations of hosts, path prefixes or vendor
credentials. The launcher and gateway MUST use the same header name as the
service; a custom server can configure that name however it normally reads its
manifest/configuration. No particular SDK or runtime configuration loader is
required by this protocol.

Without run support, preserve the current interface:

- Health returns HTTP 200 and JSON such as `{"status":"healthy"}`. Existing
  health bodies, such as `{"ok":true}`, remain valid; callers use the status for
  readiness and MUST NOT require new response fields.
- Seed receives the service's existing fixture JSON directly. Its successful
  response is HTTP 2xx, for example `{"status":"ok","seeded":{"items":2}}`.
  The fixture schema, merge/replacement rules, and additional response fields
  remain service-specific. No `run_id` or `run_token` is required.
- Reset accepts the existing bodyless POST and returns HTTP 2xx, for example
  `{"status":"ok"}`. It restores the service's normal clean initial state.
  For an import-capable service with a successful import, it instead restores
  the latest process-local import baseline, as required by the existing
  [import contract](import-contract.md). A fixture seed does not silently change
  that import baseline.

Global services provide no isolation: callers needing concurrent independent
worlds must use separate service instances or a service with `runs: true`.
An absent run token MUST NOT make a run-capable service fall back to global
state. Authentication requirements below apply independently of `runs`.

## Isolated run lifecycle (`runs: true`)

### Seed creates a run

`POST /_doubleagent/seed` takes the service's fixture JSON, with control
authentication if enabled. There is no mandatory `world` or `services` wrapper:
those may be part of a particular service's documented fixture schema.

```http
POST /_doubleagent/seed
X-Doubleagent-Control-Token: <control token>
Content-Type: application/json

{"items":[{"id":"item-1","title":"Example"}]}
```

A successful seed returns HTTP 2xx and a JSON object with two nonempty strings:

```json
{"run_id":"opaque-run-id","run_token":"opaque-secret-run-token"}
```

Additional service-specific fields (counts, version, world identifiers/hashes)
are permitted. `run_id` identifies the run for control operations; it is not an
API credential. `run_token` authorizes vendor-facing access to that run only.
Both are opaque: callers MUST NOT infer a format or derive one from the other.
A service MUST issue a fresh ID and an unguessable token for each seed, never
reuse a revoked token, and keep the control token distinct from every run token.

The service validates and constructs the entire candidate world before
publishing it. A rejected seed returns a non-2xx response, creates no accessible
run, and changes no existing run. Each successful seed starts from its fixture,
not another run's mutated state. Every mutable resource, ID counter, issued fake
session, file and git repository belonging to a run MUST be isolated from other
runs. Shared immutable fixture objects are allowed. The service MUST NOT mutate
the caller's fixture or a shared seed baseline through API writes.

### API requests select one run

The gateway adds the configured header to every vendor-facing request:

```http
GET /items/item-1
X-Doubleagent-Run-Token: <run token>
X-Original-Host: api.example.test
```

The header carries the raw token, without a `Bearer ` prefix. HTTP header names
are case-insensitive. Configuration MUST use a valid HTTP header field name,
MUST NOT use `Authorization`, `Host`, `X-Original-Host`,
`X-Doubleagent-Control-Token`, or a hop-by-hop/framing header, and MUST be agreed
per service before routing begins. For example, a service can choose
`X-Eval-Run` instead of the default. Duplicate or empty run-token headers are
invalid; a missing, invalid, unknown or revoked token MUST be rejected without
reading or changing any run (HTTP 401). The service MUST NOT echo tokens in
errors or include them in logs. Control tokens MUST NOT authorize API access.

Run selection is independent of the vendor API's `Authorization` header,
request body and cookies. With a valid run header, a fake may implement its own
vendor authentication simulation (including a fake session exchange), but those
credentials MUST NOT select a different run. A service MAY retain explicitly
documented legacy run-token transports for direct local clients. Those aliases
are optional, are never required of a user-written fake, and MUST NOT override a
present run header or rescue an invalid one. Do not require a real vendor
credential to select a run. Gateway routing and credential removal are owned by
[ISL-3414](https://linear.app/islo/issue/ISL-3414), not by the fake.

### Reset disposes of a run

```http
POST /_doubleagent/reset
X-Doubleagent-Control-Token: <control token>
Content-Type: application/json

{"run_id":"opaque-run-id"}
```

Reset returns HTTP 2xx after revoking the token and removing that run's mutable
state and private files. It does not reseed the same run or reset any other run.
A missing/empty/non-string `run_id` is an invalid request (HTTP 400 or 422), not
an instruction to clear every run. Reset of a well-formed unknown/already-reset
ID succeeds as an idempotent no-op. Authenticate control access before looking
up IDs. Run tokens cannot reset even their own run.

Requests and reset MUST be coordinated: after reset completes, no in-flight
request can publish a write to the disposed run, and subsequent requests using
its token fail. Process-local state is sufficient; persistence across restarts,
TTLs, run listing and automatic eviction are not required. A service that loses
its runs on restart rejects the old tokens. Health is service-wide and never
requires a run token.

## Control authentication

The canonical control credential is the raw secret in
`X-Doubleagent-Control-Token`. A service MUST support this header when control
authentication is enabled. The operator provides the service's secret using its
normal configuration (for example `DA_CONTROL_TOKEN`); it is never returned by
seed or handed to the agent/gateway as a run token.

For **private local use**, the operator MAY leave the control token unset. For
**hosted use**, including a service exposed through a public share or tunnel,
the operator MUST configure a nonempty control token and the service MUST
require it on every `/_doubleagent/*` request, including health, optional
endpoints, and unknown control paths. A hosted service MUST refuse to start
without it; hosted mode must be an explicit deployment setting, not inferred
from `Host` or `X-Original-Host`. No standard hosted-mode flag is prescribed.

When authentication is enabled, missing, empty, duplicated or incorrect control
credentials return HTTP 401 before any control operation. Compare secrets
without leaking their value. A run token never authorizes control operations.
A service MAY accept `Authorization: Bearer <control token>` as a legacy alias
on endpoints where Authorization has no other meaning. If the canonical header
is present it is authoritative, including when invalid; an alias must not
bypass it. In particular, live import already uses Authorization for the
**source vendor token**, so hosted import uses the dedicated control header
alongside that bearer token. This preserves the import request format and keeps
source, control and run credentials separate. Control authentication does not
require global services to issue run tokens.

## Original host and API paths

The upstream connection's `Host` may name the share or local server. The gateway
supplies `X-Original-Host` as context for the host the client originally called.
A single-service fake MAY ignore this context and serve its own API directly.
The optional [combined dispatcher](../services/dispatcher/README.md) implements
strict claims after SDK run authentication and logs unsupported dispatches.
A fake supporting several vendor host surfaces MAY use it to distinguish those
surfaces (for example GitHub API versus git); it MUST NOT use it as a credential,
a run selector, an outbound destination, or a reason to contact the real vendor.
An unknown surface receives an unsupported-request error, never a live fallback.
Direct local clients can omit the header. Deployments trusting it for surface
selection must arrange for their ingress to replace caller-supplied values.

A GitHub REST fake MUST accept both `/api/v3/repos/acme/widgets/issues` and
`/repos/acme/widgets/issues`, and similarly for every REST route it implements.
The two forms use the same run, resources, methods, query parameters, request
bodies and response/error semantics. Strip at most one leading `/api/v3` at a
path boundary; do not strip it from arbitrary path components or control paths.
This requirement does not move GraphQL or git under the REST prefix: their
vendor paths remain service-specific (the existing eval GitHub fake uses
`/api/graphql`, Linear uses `/graphql`, and git smart HTTP uses
`/owner/repo.git/...`). Separate
services can both implement `/graphql`; this protocol does not choose which
service receives an incoming request.

## Advertised URLs (`--base-url`)

A service returning URLs to its own resources MUST accept a startup
`--base-url <public-origin>` option. An origin consists of an HTTP or HTTPS
scheme, host and optional port, without user information, a non-root path,
query or fragment. Normalize a trailing slash. Invalid values fail startup.
For local use the option MAY default to the listening origin; hosted services
advertising URLs MUST be started with the externally reachable origin.

For example, `--base-url https://fake.example.test` makes a GitHub fake return
`clone_url: https://fake.example.test/acme/widgets.git` and
`html_url: https://fake.example.test/acme/widgets`. A local origin can include
its port, such as `http://127.0.0.1:8080`. Preserve resource paths and supported
query/fragment components when rewriting a fake-owned URL. Apply the same rule
to URLs constructed from fixtures and API writes, not just seed responses.
External links that do not refer to fake-owned resources remain unchanged.
Neither the backend's `Host` nor `X-Original-Host` overrides this explicit base.
Tokens MUST NOT be embedded in advertised URLs.

The option controls what the service advertises; it neither enables TLS nor
sets up routing. How a client reaches those URLs belongs to the deployment.

## Existing-fake compatibility assessment

Checked against `islo-evals` main commit
`3fd881f50cefa621c5fd5baa5da7e4720a23ef96` and this repository's pre-spec main
`511c7568cf3f07fa2645a5179963cb54865943a0`. The three fakes being moved are
**GitHub, Islo and Linear** in `islo-evals/doubleagent/`. Their current combined
server is not the registry's simpler `services/github` fake. The table records
which target behavior their move implementations must preserve or adapt; it
does not claim that they already implement the new manifest or headers.

| Need / source in `islo-evals` | Contract decision and move obligation |
| --- | --- |
| All three: `server.py`, `store.py`, `service.py` | Opt into `runs: true`; preserve independent mutable worlds, validation-before-publication, private files and revoke-on-reset. The current server already creates run IDs/tokens and resets by ID. Add canonical run/control header support; preserve bearer control auth only as an optional alias. Health's current `ok` body remains valid. |
| Combined seed: `server.py:control`, `services.py` | Today `services: {github: ..., islo: ..., linear: ...}` shares one token and returns world IDs/hashes and a version. Each moved service accepts its own existing world schema directly and returns its own ID/token; keep useful provenance as extra response fields. The runner seeds/resets each service and configures its gateway route with that service's token. A shared multi-service token or generic seed envelope is not required. |
| GitHub: `github/run.py`, `github/git.py`, `github/service.py`, `docs/api.md` | Keep REST, GraphQL and git on the same per-run world, private git refs and immutable blob/store inputs. Add the unprefixed REST form alongside its current `/api/v3` form. Preserve GraphQL and git paths and rejected-request rollback. Replace credential-based run selection with the configured header; Basic/Bearer/token compatibility is optional. `--base-url` supplies advertised clone and browser links. Existing git/object-root options remain service-specific. |
| Islo: `islo/service.py`, `islo/auth.py`, `islo/run.py`, `docs/islo.md` | Keep the existing top-level CLI routes, access-key exchange, session JWT behavior and run-owned writes. Select the run from the gateway header even on `/auth/token`; `access_key` and later bearer JWTs simulate authentication inside that selected run and must not cross runs. Rewrite fake-owned API/websocket links from `--base-url` (using the corresponding ws/wss scheme for websockets). No path-prefix or credential-claim registration is needed. |
| Linear: `linear/service.py`, `linear/run.py`, `docs/linear.md` | Serve `POST /graphql` directly in its separate service. Keep its JSON/GraphQL envelopes, validation and run-owned issue/comment mutations. Its current `Host: api.linear.app` claim is unnecessary for a dedicated upstream; it can ignore `X-Original-Host`. Raw/bearer vendor Authorization is no longer needed for run selection. |
| Current combined routing: `service.py:Registry`, `services.py` | Host, prefix and issued-credential claims are internal to that combined server, not required service metadata. Gateway routes select the separate upstreams; overlapping GraphQL paths need no new claim mechanism in this protocol. |
| Current call collection: `server.py`, `runner/doubleagent.py` | The old server's `/calls` and runner collection are not part of this contract. The runner switch must use Islo gateway spans for request evidence rather than require `/calls` from moved or user-written fakes. Existing optional debugging endpoints can remain, without becoming protocol requirements. |
| Existing registry fakes and live import in this repo | Missing `runs` keeps their global fixture/reset behavior, including the imported reset baseline. No manifest edits or run-token support are required of them by publishing this spec. Hosted deployment adds control protection; an import-capable fake uses the separate header without replacing the source bearer token. |

This accounts for all three fakes' control lifecycle, fixture formats, run
selection, host/path handling, authentication simulation, files, advertised
URLs and evidence collection. The mappings above are requirements for the
already-planned SDK, move and runner-switch work, not additional implementation
in this documentation change. There are no undecided protocol extensions needed
for those needs. Eval and gateway owners review these boundaries on the spec PR.

## Outside this contract

TLS termination/certificates, public shares, gateway route selection and
host/prefix/credential claims are deployment or gateway concerns. Service
metadata MUST NOT be interpreted as permission to intercept a host, claim a
prefix or inject a credential. No such claim schema is defined here.

There is no required call log, `/calls` endpoint, event-log format or call-log
export capability. Islo's gateway spans record what the agent called. The
existing optional `/_doubleagent/events` debugging endpoint and vendor webhook
behavior do not create an observability requirement for a simple fake.


## Optional diagnostics

The SDK permits a service to implement an `events(run)` hook. Its
`GET /_doubleagent/events?run_id=ID` endpoint requires the same control
authentication as other control operations and runs under the run lock.
Services without that hook return an unsupported error. Event schema is
service-specific; credentials must never be returned. The combined dispatcher
uses metadata-only routing diagnostics, not the legacy eval call-log schema.
