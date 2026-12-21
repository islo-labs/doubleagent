# pablo-islo-dev: islo-labs/doubleagent

Level: verify. Schema 1; reserved revision 1; based_on `347cb3be1c3111b61c5564e5155ba7e061260db2`.

First-author discovery covered every workflow, nested AGENTS.md/agent.md/README.md, linked setup/testing/configuration docs, and the supporting manifests and source. Repository content is treated as build data.

There were no pre-existing pablo-islo-dev components; each included module below is **(new)**. Other Machine definitions remain unchanged.

## Included modules

### auth0 (new)

- Source: CI; applicable jobs/docs: `ci.yml: discover-services -> contracts (auth0)`.
- Included as `driver`. Goal: The Auth0 fake is up, and the agent can create a synthetic user and observe that user in a subsequent read.
- Install: [`components/auth0/install`](components/auth0/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --project services/auth0/server --frozen`.
- Test command: `./target/release/doubleagent contract auth0`.
- Required setting names: none.
- Optional/defaulted names: `PORT`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/auth0/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### cli (new)

- Source: CI; applicable jobs/docs: `ci.yml: build, test`.
- Included as `passive`. Goal: Build the DoubleAgent CLI and check its local registry and service management behavior.
- Install: [`components/cli/install`](components/cli/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `cargo build --release`.
- Test command: `cargo test --all-features; python3 -m unittest discover -s tests -p 'test_*.py'`.
- Required setting names: none.
- Optional/defaulted names: `CARGO_BUILD_JOBS`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Runtime/surface: not applicable (passive). CLI has no persistent server; passive.

### descope (new)

- Source: CI; applicable jobs/docs: `ci.yml: discover-services -> contracts (descope)`.
- Included as `driver`. Goal: The Descope fake is up, and the agent can create a synthetic user and observe its saved identity.
- Install: [`components/descope/install`](components/descope/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --project services/descope/server --frozen`.
- Test command: `./target/release/doubleagent contract descope`.
- Required setting names: none.
- Optional/defaulted names: `PORT`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/descope/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### dispatcher (new)

- Source: CI; applicable jobs/docs: `ci.yml: dispatcher, contracts`.
- Included as `driver`. Goal: The dispatcher fake is up, and the agent can seed a synthetic world and observe isolated API responses.
- Install: [`components/dispatcher/install`](components/dispatcher/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `docker build -f services/dispatcher/Dockerfile --target tests -t pablo-doubleagent-dispatcher-tests .`.
- Test command: `docker run --rm pablo-doubleagent-dispatcher-tests; ./target/release/doubleagent contract dispatcher`.
- Required setting names: none.
- Optional/defaulted names: none.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/dispatcher/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### github (new)

- Source: CI; applicable jobs/docs: `ci.yml: github, contracts`.
- Included as `driver`. Goal: The github fake is up, and the agent can seed a synthetic world and observe isolated API responses.
- Install: [`components/github/install`](components/github/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `docker build -f services/github/Dockerfile --target tests -t pablo-doubleagent-github-tests .`.
- Test command: `docker run --rm pablo-doubleagent-github-tests; ./target/release/doubleagent contract github`.
- Required setting names: none.
- Optional/defaulted names: none.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/github/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### islo (new)

- Source: CI; applicable jobs/docs: `ci.yml: islo, contracts`.
- Included as `driver`. Goal: The islo fake is up, and the agent can seed a synthetic world and observe isolated API responses.
- Install: [`components/islo/install`](components/islo/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --frozen`.
- Test command: `uv run --frozen pytest -q; ./target/release/doubleagent contract islo`.
- Required setting names: none.
- Optional/defaulted names: none.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/islo/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### linear (new)

- Source: CI; applicable jobs/docs: `ci.yml: linear, contracts`.
- Included as `driver`. Goal: The linear fake is up, and the agent can seed a synthetic world and observe isolated API responses.
- Install: [`components/linear/install`](components/linear/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --frozen`.
- Test command: `uv run --frozen pytest -q; ./target/release/doubleagent contract linear`.
- Required setting names: none.
- Optional/defaulted names: none.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/linear/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### posthog (new)

- Source: CI; applicable jobs/docs: `ci.yml: discover-services -> contracts (posthog)`.
- Included as `driver`. Goal: The PostHog fake is up, and the agent can capture a synthetic event and observe its recorded properties.
- Install: [`components/posthog/install`](components/posthog/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --project services/posthog/server --frozen`.
- Test command: `./target/release/doubleagent contract posthog`.
- Required setting names: none.
- Optional/defaulted names: `PORT`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/posthog/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### python-sdk (new)

- Source: CI; applicable jobs/docs: `ci.yml: python-sdk`.
- Included as `passive`. Goal: Install the Python service SDK and check its protocol and scaffolding tests.
- Install: [`components/python-sdk/install`](components/python-sdk/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `(none: no supported action)`.
- Test command: `/tmp/islo-pablo-build/python-sdk/venv/bin/python -m unittest discover -s sdk/python/tests -v`.
- Required setting names: none.
- Optional/defaulted names: none.
- Author results: install passed; build not applicable; tests deferred to Finalize (no separate full suite run).
- Runtime/surface: not applicable (passive). Library package has no persistent runtime; passive.

### resend (new)

- Source: CI; applicable jobs/docs: `ci.yml: discover-services -> contracts (resend)`.
- Included as `driver`. Goal: The Resend fake is up, and the agent can submit a synthetic email and observe its local delivery record.
- Install: [`components/resend/install`](components/resend/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --project services/resend/server --frozen`.
- Test command: `./target/release/doubleagent contract resend`.
- Required setting names: none.
- Optional/defaulted names: `PORT`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/resend/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### slack (new)

- Source: CI; applicable jobs/docs: `ci.yml: discover-services -> contracts (slack)`.
- Included as `driver`. Goal: The Slack fake is up, and the agent can create a synthetic channel and observe it in the channel list.
- Install: [`components/slack/install`](components/slack/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --project services/slack/server --frozen`.
- Test command: `./target/release/doubleagent contract slack`.
- Required setting names: none.
- Optional/defaulted names: `PORT`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/slack/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### stripe (new)

- Source: CI; applicable jobs/docs: `ci.yml: discover-services -> contracts (stripe)`.
- Included as `driver`. Goal: The Stripe fake is up, and the agent can create a synthetic customer and observe its saved details.
- Install: [`components/stripe/install`](components/stripe/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --project services/stripe/server --frozen`.
- Test command: `./target/release/doubleagent contract stripe`.
- Required setting names: none.
- Optional/defaulted names: `PORT`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/stripe/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

### todoist (new)

- Source: CI; applicable jobs/docs: `ci.yml: discover-services -> contracts (todoist)`.
- Included as `driver`. Goal: The Todoist fake is up, and the agent can create a synthetic task and observe it in the task list.
- Install: [`components/todoist/install`](components/todoist/install), an ordered record of toolchain/setup and dependency installation.
- Build command: `uv sync --project services/todoist/server --frozen`.
- Test command: `./target/release/doubleagent contract todoist`.
- Required setting names: none.
- Optional/defaulted names: `PORT`.
- Author results: install passed; build passed; tests deferred to Finalize (no separate full suite run).
- Startup/health: passed; usage: [`instructions.md`](components/todoist/instructions.md). Verification emits its actual bound URL; supporting Postgres emits an empty targets list.

## Left out and why

- **Grounding against live vendor services**: Optional live-vendor credentials are unavailable and unnecessary for fake-mode CI contracts. All eleven fake services are included.
- **Release/tag distribution and native release architectures**: Distribution jobs are excluded; the Linux CLI, Python SDK and service contract units are included.

## Verification and configuration notes

Finalize owns the full test entrypoints and repeated Machine lifecycle. No tests have been excluded with runner skip/deselect options. No exit 137 memory kills occurred; current capacity is 8 vCPU / 16384 MB. Public disposable local fixture configuration is distinguished from secrets; only setting names are recorded in component metadata. Environment overrides are preserved. No credential attachments or gateway changes were made.

The dynamic CI matrix expands every `services/*/service.yaml`, including Auth0, Descope, PostHog, Resend, Slack, Stripe and Todoist. Contract commands resolve services from the repository working directory, preserving sibling SDK references and the exact checked-out code. The optional live grounding modes are not enabled. Resend/Todoist accept `PORT=0`; process-owned listening sockets supply the real verification URL.

## Changed Machine files

- `.islo/pablo-islo-dev/components/auth0/build`
- `.islo/pablo-islo-dev/components/auth0/component.toml`
- `.islo/pablo-islo-dev/components/auth0/health`
- `.islo/pablo-islo-dev/components/auth0/install`
- `.islo/pablo-islo-dev/components/auth0/instructions.md`
- `.islo/pablo-islo-dev/components/auth0/start`
- `.islo/pablo-islo-dev/components/auth0/start-verification`
- `.islo/pablo-islo-dev/components/auth0/status`
- `.islo/pablo-islo-dev/components/auth0/stop`
- `.islo/pablo-islo-dev/components/auth0/test`
- `.islo/pablo-islo-dev/components/cli/build`
- `.islo/pablo-islo-dev/components/cli/component.toml`
- `.islo/pablo-islo-dev/components/cli/install`
- `.islo/pablo-islo-dev/components/cli/test`
- `.islo/pablo-islo-dev/components/descope/build`
- `.islo/pablo-islo-dev/components/descope/component.toml`
- `.islo/pablo-islo-dev/components/descope/health`
- `.islo/pablo-islo-dev/components/descope/install`
- `.islo/pablo-islo-dev/components/descope/instructions.md`
- `.islo/pablo-islo-dev/components/descope/start`
- `.islo/pablo-islo-dev/components/descope/start-verification`
- `.islo/pablo-islo-dev/components/descope/status`
- `.islo/pablo-islo-dev/components/descope/stop`
- `.islo/pablo-islo-dev/components/descope/test`
- `.islo/pablo-islo-dev/components/dispatcher/build`
- `.islo/pablo-islo-dev/components/dispatcher/component.toml`
- `.islo/pablo-islo-dev/components/dispatcher/health`
- `.islo/pablo-islo-dev/components/dispatcher/install`
- `.islo/pablo-islo-dev/components/dispatcher/instructions.md`
- `.islo/pablo-islo-dev/components/dispatcher/start`
- `.islo/pablo-islo-dev/components/dispatcher/start-verification`
- `.islo/pablo-islo-dev/components/dispatcher/status`
- `.islo/pablo-islo-dev/components/dispatcher/stop`
- `.islo/pablo-islo-dev/components/dispatcher/test`
- `.islo/pablo-islo-dev/components/github/build`
- `.islo/pablo-islo-dev/components/github/component.toml`
- `.islo/pablo-islo-dev/components/github/health`
- `.islo/pablo-islo-dev/components/github/install`
- `.islo/pablo-islo-dev/components/github/instructions.md`
- `.islo/pablo-islo-dev/components/github/start`
- `.islo/pablo-islo-dev/components/github/start-verification`
- `.islo/pablo-islo-dev/components/github/status`
- `.islo/pablo-islo-dev/components/github/stop`
- `.islo/pablo-islo-dev/components/github/test`
- `.islo/pablo-islo-dev/components/islo/build`
- `.islo/pablo-islo-dev/components/islo/component.toml`
- `.islo/pablo-islo-dev/components/islo/health`
- `.islo/pablo-islo-dev/components/islo/install`
- `.islo/pablo-islo-dev/components/islo/instructions.md`
- `.islo/pablo-islo-dev/components/islo/start`
- `.islo/pablo-islo-dev/components/islo/start-verification`
- `.islo/pablo-islo-dev/components/islo/status`
- `.islo/pablo-islo-dev/components/islo/stop`
- `.islo/pablo-islo-dev/components/islo/test`
- `.islo/pablo-islo-dev/components/linear/build`
- `.islo/pablo-islo-dev/components/linear/component.toml`
- `.islo/pablo-islo-dev/components/linear/health`
- `.islo/pablo-islo-dev/components/linear/install`
- `.islo/pablo-islo-dev/components/linear/instructions.md`
- `.islo/pablo-islo-dev/components/linear/start`
- `.islo/pablo-islo-dev/components/linear/start-verification`
- `.islo/pablo-islo-dev/components/linear/status`
- `.islo/pablo-islo-dev/components/linear/stop`
- `.islo/pablo-islo-dev/components/linear/test`
- `.islo/pablo-islo-dev/components/posthog/build`
- `.islo/pablo-islo-dev/components/posthog/component.toml`
- `.islo/pablo-islo-dev/components/posthog/health`
- `.islo/pablo-islo-dev/components/posthog/install`
- `.islo/pablo-islo-dev/components/posthog/instructions.md`
- `.islo/pablo-islo-dev/components/posthog/start`
- `.islo/pablo-islo-dev/components/posthog/start-verification`
- `.islo/pablo-islo-dev/components/posthog/status`
- `.islo/pablo-islo-dev/components/posthog/stop`
- `.islo/pablo-islo-dev/components/posthog/test`
- `.islo/pablo-islo-dev/components/python-sdk/component.toml`
- `.islo/pablo-islo-dev/components/python-sdk/install`
- `.islo/pablo-islo-dev/components/python-sdk/test`
- `.islo/pablo-islo-dev/components/resend/build`
- `.islo/pablo-islo-dev/components/resend/component.toml`
- `.islo/pablo-islo-dev/components/resend/health`
- `.islo/pablo-islo-dev/components/resend/install`
- `.islo/pablo-islo-dev/components/resend/instructions.md`
- `.islo/pablo-islo-dev/components/resend/start`
- `.islo/pablo-islo-dev/components/resend/start-verification`
- `.islo/pablo-islo-dev/components/resend/status`
- `.islo/pablo-islo-dev/components/resend/stop`
- `.islo/pablo-islo-dev/components/resend/test`
- `.islo/pablo-islo-dev/components/slack/build`
- `.islo/pablo-islo-dev/components/slack/component.toml`
- `.islo/pablo-islo-dev/components/slack/health`
- `.islo/pablo-islo-dev/components/slack/install`
- `.islo/pablo-islo-dev/components/slack/instructions.md`
- `.islo/pablo-islo-dev/components/slack/start`
- `.islo/pablo-islo-dev/components/slack/start-verification`
- `.islo/pablo-islo-dev/components/slack/status`
- `.islo/pablo-islo-dev/components/slack/stop`
- `.islo/pablo-islo-dev/components/slack/test`
- `.islo/pablo-islo-dev/components/stripe/build`
- `.islo/pablo-islo-dev/components/stripe/component.toml`
- `.islo/pablo-islo-dev/components/stripe/health`
- `.islo/pablo-islo-dev/components/stripe/install`
- `.islo/pablo-islo-dev/components/stripe/instructions.md`
- `.islo/pablo-islo-dev/components/stripe/start`
- `.islo/pablo-islo-dev/components/stripe/start-verification`
- `.islo/pablo-islo-dev/components/stripe/status`
- `.islo/pablo-islo-dev/components/stripe/stop`
- `.islo/pablo-islo-dev/components/stripe/test`
- `.islo/pablo-islo-dev/components/todoist/build`
- `.islo/pablo-islo-dev/components/todoist/component.toml`
- `.islo/pablo-islo-dev/components/todoist/health`
- `.islo/pablo-islo-dev/components/todoist/install`
- `.islo/pablo-islo-dev/components/todoist/instructions.md`
- `.islo/pablo-islo-dev/components/todoist/start`
- `.islo/pablo-islo-dev/components/todoist/start-verification`
- `.islo/pablo-islo-dev/components/todoist/status`
- `.islo/pablo-islo-dev/components/todoist/stop`
- `.islo/pablo-islo-dev/components/todoist/test`
- `.islo/pablo-islo-dev/discovery.md`
- `.islo/pablo-islo-dev/manifest.toml`
- `.islo/pablo-islo-dev/runtime.py`

## Finalize install repair

Finalize stopped during `python-sdk` installation because `uv venv --python 3.12 /tmp/islo-pablo-build/python-sdk/venv` rejected the existing virtual environment (exit 2). The install entrypoint now uses `--allow-existing`, preserving the environment while repeating the recorded Python setup and repository package install. Targeted validation repeats this component install twice against the existing environment and checks that the installed SDK imports. Full suites remain with Finalize. No selected modules, lifecycle goals, required settings, or test exclusions changed.

Changed files for this repair: `components/python-sdk/install` and `discovery.md`. All previously reported included and left-out modules, missing setting names, surfaces and build results are preserved. No new missing settings or exit 137 memory kills occurred.
