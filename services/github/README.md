# GitHub service

The eval GitHub fake is now an independent service on `doubleagent-sdk`: REST,
GraphQL and real git smart HTTP share one isolated world per run. It never
contacts live GitHub. Supported routes, world fields and sparse-world limits
are in [the API reference](docs/api.md). The schema and its attribution are
kept together in [doubleagent/github](doubleagent/github/SCHEMA_LICENSE.md).

Run from this directory with Python 3.12 and Git 2.47 or newer:

```sh
uv sync --frozen
uv run python -m doubleagent.github.fixtures /tmp/github-fixture
DA_CONTROL_TOKEN=local-control uv run python server/main.py \
  --host 127.0.0.1 --port 8080 \
  --git-root /tmp/github-fixture/git --object-root /tmp/github-fixture/objects \
  --base-url http://127.0.0.1:8080
```

The registry CLI uses the same `server/main.py` through `service.yaml`. Storage
options also accept `DA_GIT_ROOT` and `DA_OBJECT_ROOT`. Their defaults are
`/data/git` and `/data/objects`; sparse worlds need neither store. Shared stores
are immutable inputs; every run gets its own selected git history without
alternates or hardlinks. Read-only mounts work.

Seed by posting the world JSON directly to `/_doubleagent/seed`, with the raw
control token in `X-Doubleagent-Control-Token`. The returned `run_token` goes in
`X-Doubleagent-Run-Token` on API and git requests. Reset posts `{"run_id":"..."}`
with control authentication. Hosted startup uses `--hosted` and requires both
`DA_CONTROL_TOKEN` and an explicit public `--base-url`. The gateway owns TLS and
injects the configured run header (`--run-token-header` / `DA_RUN_TOKEN_HEADER`).
Vendor Basic/Bearer credentials never replace that header in the service.

REST accepts both `/repos/...` and `/api/v3/repos/...`. GraphQL accepts
`/graphql`, `/api/graphql` and `/api/v3/graphql`. The gateway supplies
`X-Original-Host: api.github.com` for REST/GraphQL and `github.com` for git.
Direct local clients can omit it. Advertised URLs always use `--base-url`.

## Verification

```sh
DA_GH=$(sh scripts/install_gh.sh)
export DA_GH
GH_TEST_BIN=$DA_GH uv run --frozen pytest -q
uv run --frozen python -m scripts.list_routes --check
uv run --frozen ruff check doubleagent scripts tests server contracts
uv run --frozen ruff format --check doubleagent scripts tests server contracts
uv run --frozen python -m scripts.prove_local
./scripts/prove_container.sh --out /tmp/github-proof
```

The proof drives gh 2.102.0, git and curl through a **test-only** TLS ingress into
the deployed SDK HTTP front. It exercises reads and mutations, clone, shallow
clone, fetch, checkout and push, and reports `run_isolation` and
`seed_unchanged`. `DA_PROOF_PORT` configures its local ingress (default 18440).
The container script builds from the repository root, includes a synthetic
fixture, launches a read-only container and cleans it up on exit.

For matching Git and Python versions, run all GitHub tests in the image:

```sh
# From the repository root
docker build -f services/github/Dockerfile --target tests -t doubleagent-github-tests .
docker run --rm doubleagent-github-tests
```

The moved GitHub test bodies retain their eval imports via `tests/conftest.py`
and `scripts/testing.py`. Shared core tests for Islo JWT token shape, TLS CLI
configuration and multi-service routing stay in evals. The old PyGithub
`contracts/test_issues.py` and `test_repos.py` are retired: they require global
reset and repository creation, which this fake does not implement. The registry
contract command now runs the SDK's reusable protocol contracts against its
started service. Public response-shape contracts move with the fake.

The original eval fake and `case_builder/github` integration tests stay in
`islo-evals`; the runner-switch ticket removes the duplicate later. This move
adds no GitHub behaviors beyond path compatibility and service protocol
adaptation. Unsupported behavior still fails explicitly.

## Replay a dataset request log

Prepare one item's world and its shared stores in the private eval checkout.
Record its GitHub API calls against the original fake, then replay the same log
against both services, freshly seeded each time. Launch both with the same
advertised base URL and immutable inputs. The log may contain either request
objects or eval/gateway rows with a `request` member; non-GitHub rows are skipped.

```sh
# From this directory; DA_CONTROL_TOKEN is the chosen local proof credential.
uv run --frozen python -m scripts.replay --legacy --url http://127.0.0.1:18641 \
  --world /tmp/private-replay/world.json --requests /tmp/private-replay/requests.jsonl \
  --out /tmp/private-replay/before.json
uv run --frozen python -m scripts.replay --url http://127.0.0.1:18642 \
  --world /tmp/private-replay/world.json --requests /tmp/private-replay/requests.jsonl \
  --out /tmp/private-replay/after.json --compare /tmp/private-replay/before.json
```

The comparison covers status, JSON/binary body, and API response headers,
excluding transport-specific Date/Server/length fields. Git call rows contain
pack hashes rather than replayable bodies; real-client git tests cover that
protocol. Keep dataset worlds, logs and replies private and outside this repo;
the command prints only counts, hashes and the equality result. The SDK and
service package do not import the eval world builder.
