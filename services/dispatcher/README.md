# Combined private-share dispatcher

This optional deployable service in `islo-labs/doubleagent` composes the current
GitHub, Linear and Islo SDK services behind one HTTP listener and one isolated
run token. It owns dispatch only; vendor operations remain in their packages.
It never forwards to real services. The existing individual service launchers
and `--base-url` behavior remain supported.

## Run from a full checkout

```sh
cd services/dispatcher
uv sync --frozen
# Use an operator-supplied DA_CONTROL_TOKEN, separate from every run token.
uv run --frozen python server/main.py --hosted --base-url https://YOUR_PRIVATE_SHARE
```

The full checkout is required for path dependencies. With the CLI's local-source
launcher, `doubleagent start --local /path/to/doubleagent/services/dispatcher
--hosted --control-token-file /secure/control-token --base-url https://YOUR_PRIVATE_SHARE` is equivalent. No registry install
or URL override is needed in the eval sandbox. A trusted runner seeds through the
control plane, keeps its control token private and puts only the returned run
token in the gateway profile. Use `fixtures/example.json` for a sparse local
world, or supply worlds with GitHub git/object roots using `--git-root` and
`--object-root`. The example has no git history and is not a git parity fixture.

`POST /_doubleagent/seed` accepts `{"services":{"github":WORLD,"linear":WORLD,
"islo":WORLD}}`. Any nonempty subset is allowed. All fixture validation precedes
publication; a failed seed cannot change existing runs. Successful seeds return
`run_id` and `run_token`. Reset revokes the whole combined run and removes private
files. Service instances share no mutable worlds across runs. Unsupported or
unseeded services return a 404 and an unsupported diagnostic.

Build the hosted image from the repository root:

```sh
docker build -f services/dispatcher/Dockerfile -t doubleagent-dispatcher .
# Start with DA_CONTROL_TOKEN and an exact private-share --base-url.
```

TLS and private-share cookies belong to the ingress; this service speaks HTTP.
Hosted mode refuses startup without a control token and explicit base URL.
Do not publish an unauthenticated control listener.

## Routing and credentials

The SDK validates the configured run header before inspecting original-host
context. Missing, invalid, duplicate, empty and revoked tokens return 401;
vendor Authorization and the control token cannot rescue them. The default is
`X-Doubleagent-Run-Token`; `--run-token-header` is supported for local integrations.
The milestone gateway uses the default header.

| Exact host | Fake |
| --- | --- |
| api.github.com, github.com, raw.githubusercontent.com, github.fake.islo.dev | GitHub |
| api.linear.app, linear.fake.islo.dev | Linear |
| api.islo.dev, islo.fake.islo.dev | Islo |

An authenticated `X-Original-Host` takes precedence over the connection Host and
all prefix or issued-session hints. Unknown, malformed and duplicated original
hosts fail closed. There is no default fake. When the original-host header is
absent, a claimed direct Host wins, then an Islo-issued session, then local
prefixes: `/api/v3` and `/api/graphql` for GitHub, `/graphql` for Linear, and
`/auth/token`, `/factories`, `/job-runs`, `/compute-events`, `/integrations`,
`/tenants` and `/sandboxes` for Islo. These prefixes retain the phase-one endpoint shapes;
a transport adapter must supply the SDK run header. The legacy evals server's
vendor-only run-token transports are not implemented here.

Both `/graphql` APIs dispatch by the original host. GitHub REST accepts public
paths and `/api/v3` aliases; git uses `github.com`. The verifier GitHub alias
accepts API paths and git. Islo routed requests need no vendor credential: the
run header authorizes that run. Local Islo clients retain their existing key/JWT
exchange; a session cannot select a different run.

Authenticated routed Islo replies retain canonical API and compute origins,
including `https://api.islo.dev` and `wss://api.islo.dev` in region discovery.
Clients following the advertised compute origin re-enter the inspected Islo
route. Local replies still adapt those URLs to the explicit `--base-url`.

Routed GitHub replies keep canonical API, web, pagination, raw-download and
release-upload origins, including objects created earlier by local clients.
Without original-host context, replies keep the explicit local `--base-url`.
Raw GET/HEAD reads the same synthetic contents reader as REST, including binary
writes, seeded bytes and encoded paths. Refs containing `/` must be encoded as
one path segment. Directories, missing files and unsupported methods are gaps.
Release uploads remain unsupported. No external fetch or wildcard host exists.

`GET /_doubleagent/events?run_id=ID` returns metadata-only diagnostics under the
separate control credential. Events contain service, method, kind and gap text;
request credentials, bodies and query values are omitted. Run tokens cannot
read events. Full eval judging call/effect collection is outside this service's
protocol; the runner must retain its own observer. Do not equate this diagnostic
log with a parity result.

## Checks

```sh
cd services/dispatcher
DA_GH=/path/to/pinned/gh uv run --frozen pytest -q
uv run --frozen ruff check dispatcher server tests
uv run --frozen ruff format --check dispatcher server tests
```

The tests exercise the production SDK HTTP handler with synthetic worlds,
verified local TLS, real curl/git and optional pinned gh. They cover shared-path
dispatch, credentials, gap records, raw downloads, isolation, logical-failure
rollback and reset. The CI image supplies pinned gh. Also run SDK unit tests and
the GitHub, Linear and Islo suites; embedded evals tests are not standalone proof.

The milestone spike and integration plan remains in
[evals #52](https://github.com/islo-labs/islo-evals/pull/52). Its earlier embedded
service changes are superseded by this standalone implementation. The gateway
must inspect and route all five canonical hosts to the same private share under
a deny default, including exact `raw.githubusercontent.com`; no passthrough
exception is allowed. Historical partial/FIXTURE and regression reports remain
unchanged. Live private-share parity, owner/operator approval and integrated
review are later stages. No infrastructure repair, merge or deployment is part
of these implementation checks.

## Already-loaded worlds for eval clients

`python -m dispatcher.eval_server --loaded-world WORLD --root RUNTIME \
--git-root GIT --object-root OBJECTS --control-token-file TOKEN --base-url ORIGIN`
is an explicit compatibility entry point. It validates and loads an existing
service envelope before serving, then exposes the already-created session through
control-authenticated `GET /_doubleagent/session`. Seed/overlay returns 409;
reset revokes the existing session and never reloads it. The regular dispatcher
entry point and SDK-header-only authentication remain unchanged.

This mode accepts the legacy eval clients' bearer/token/basic and Linear raw
run-token aliases, plus the Islo fake key exchange and signed session. A present
invalid SDK run/control header can never be rescued by an alias. The session
contains original service world identities/hashes and read-only probe identities.
`GET /_doubleagent/calls?run_id=ID` returns the complete ordered, control-private
judge request/effect log, including rejected/unsupported calls. Authentication
headers and the Islo access key are not recorded. This log is distinct from the
normal dispatcher's metadata-only diagnostic contract.

The runtime control credential is a fresh fake-server token, not a production
credential. The server requires a nonempty regular 0600 token file owned by its
user and consumes/unlinks it before serving. Optional `--cert/--key` support local
real-client protocol tests; deployed ingress may terminate TLS as usual.

This module owns only fake-server behavior. World construction, credential scrub,
uploads, sandbox/snapshot creation, durability observations, the private catalog,
retention, restore orchestration and the eval runner stay in islo-evals #53.
No tenant world bodies, production credentials or deployment configuration are
introduced here. That consumer pins this feature's immutable Git commit; no merge
is required to consume a reviewed feature commit.
