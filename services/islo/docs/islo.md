# Islo service reference

See [the service guide](../README.md) for startup, authentication, run headers, checks and fixture provenance. The gateway selects this upstream; it has no path or credential claims. The existing top-level paths below are served directly.

## Routes

| Method | Path | Serves |
| --- | --- | --- |
| POST | `/auth/token` | Exchange the run token for a session JWT. Accepted only when the run token is the access key. |
| GET | `/integrations` | The tenant's integrations: GitHub connected, the rest not. |
| GET | `/tenants/subscription` | The tenant's plan. |
| GET | `/tenants/regions` | One compute region, whose URLs are this DoubleAgent. |
| GET | `/sandboxes` | The world's sandboxes as a page, filtered by `status`. `created_by=me` is every one of them. |
| GET | `/sandboxes/{name}` | One sandbox of the world. |
| GET | `/sandboxes/{name}/shares` | The sandbox's shared ports, as a bare array (none unless the world gives `shares`). |
| GET | `/factories` | Every factory, as a bare array. |
| GET | `/factories/-/lines` | The lines of every active factory, as a page. |
| GET | `/factories/-/line-runs` | The line runs of every active factory (filters, sort, cursor and `include=total`). A run with no line (a tenant chat) is never listed. |
| GET | `/factories/{factory}` | One factory by key or id. |
| GET | `/factories/{factory}/lines` | The lines of one factory, as a bare array. |
| GET | `/factories/{factory}/lines/{line}` | One line with its latest manifest. |
| GET | `/factories/{factory}/line-runs` | The line runs of one factory (filters, sort, cursor and `include=total`). A run with no line (a tenant chat) is never listed. |
| GET | `/factories/{factory}/line-runs/{run}` | One line run with its stages, artifacts and limits. |
| GET | `/factories/{factory}/line-runs/{run}/events` | The run's timeline, after a sequence or cursor, filtered by `event_types`. |
| POST | `/factories/{factory}/lines/{line}/runs` | Start a run of a line; a required stage parameter the body lacks is a 422. |
| POST | `/factories/{factory}/line-runs/{run}/ask` | Send a message to a run's manager. Only a cancelled run is closed to it (409); any other status takes the message (see Ask). |
| POST | `/factories/{factory}/line-runs/{run}/stop` | Stop a pending or running line run. A stopped run answers again with no new event, any other state is a 409, and `skip_current_stage` is a manager's (422). |
| POST | `/factories/{factory}/line-runs/{run}/steer` | Resume a stopped or failed line run at a stage, which runs again. A running run has no control window (409), and the stage must exist (422). |
| POST | `/factories/{factory}/line-runs/{run}/retry` | Retry the last failed stage; a run with none is a 409. |
| POST | `/factories/{factory}/line-runs/{run}/questions` | Ask the person behind a run questions. Body 422 (400 for a string question), unknown run 404, then 403 for a CLI caller. A world with `questions_actor: "manager"` records the question instead (see Questions). |
| GET | `/factories/{factory}/agents` | The Agents of one factory, newest first, as a `{items, next_cursor}` page (`limit`, `cursor`, `sort`, `type`). |
| GET | `/factories/{factory}/agents/{name}` | One Agent by name. An id in the name's place is a 404, as it is live. |
| GET | `/factories/{factory}/jobs` | The jobs of one factory, as a bare array. |
| GET | `/factories/{factory}/jobs/{job}` | One job with its latest manifest. |
| GET | `/factories/{factory}/jobs/{job}/runs` | The runs of one job, newest first, as a bare array. |
| GET | `/factories/{factory}/jobs/{job}/runs/{run}` | One job run with its step timeline. A run `job run` started shows running once, then succeeded. |
| POST | `/factories/{factory}/jobs/{job}/runs` | Start a run of a job; it begins running. |
| POST | `/factories/{factory}/jobs/{job}/runs/{run}/stop` | Cancel a pending or running job run; a finished one is a 409. |
| GET | `/job-runs/{run}` | A job run by id alone. |
| GET | `/factories/{factory}/job-runs/{run}` | A job run by id, which must belong to the factory. |
| GET | `/compute-events/{command}` | One step command's result, from the world's `command_events`. |

The shared SDK tries the most specific routes first, so the tenant-wide `/factories/-/...` routes beat parameter routes. A `{factory}` is a key or an id. Anything else, including a known path with another method, is `404 {"detail": "Not Found"}` (FastAPI's own body, not an Islo error). Live, an unknown path is that 404, and a known path with another method is FastAPI's `405 {"detail": "Method Not Allowed"}` (measured for ISL-2882); the fake answers 404 there, and the CLI shows both as `API_REQUEST_FAILED`. Paths a tenant chat can reach that the fake does not serve, such as `.../line-runs/{run}/conversation` and `/factories/{factory}/knowledge`, exist live (200) and are gaps here.

Without an `X-Islo-Api-Version` request header, list routes answer the legacy bare JSON array: `/factories`, `.../lines`, `.../jobs` and `.../jobs/{job}/runs`. A bare array is still cut: it takes `limit` (1 to 200, default 50) and `offset`, and returns no cursor or total, so a factory with more than 50 jobs lists 50 (`islo job list` has no flag to see the rest). The paged routes (`/factories/-/lines`, `.../line-runs`, `.../events`, `.../agents`) take `limit` (1 to 200, events 1 to 500; defaults 50 and 100) and answer `{items, next_cursor}`, with `total` for `include=total` (not on agents, which have no total). A line-run or agent cursor is bound to the `sort` it was issued for, as web-api's keyset cursor is: sent with another sort it is a `400` `Invalid cursor`. `next_cursor` is `null` on the last page, so a walk ends. The reply header `X-Islo-Api-Version` names the version served; the `ListPage` envelope web-api sends to newer clients is not implemented, and the CLI never asks for it.

## Errors

Errors are web-api's `{code, message, hint?, request_id}`:

| Code | Status | When |
| --- | --- | --- |
| `AUTH_REQUIRED` | 401 | A wrong vendor bearer or `access_key` inside the selected run. No `WWW-Authenticate` challenge; invalid gateway headers use the SDK protocol 401. |
| `RESOURCE_NOT_FOUND` | 404 | Unknown resource or route. |
| `SANDBOX_NOT_FOUND` | 404 | A compute-plane sandbox that does not exist, with the message `Sandbox 'NAME' not found`. |
| `INVALID_INPUT` | 400 | An unknown `sort` (`Invalid sort field: 'x'. Allowed: [...]`) or a bad cursor, or one issued for another sort (`Invalid cursor`). |
| `INVALID_REQUEST` | 409 | A control on a run that cannot take it. An ask or a question on a cancelled line run. |
| `VALIDATION_ERROR` | 422 | A missing body field or required stage parameter, a `limit` out of bounds (`query.limit: Input should be ...`), an agent `type` that is not `prompt`, `script` or `decision`, a `stage_name` on a question to a tenant chat (`Tenant agent chats have no stages`), or a path id that is not a UUID (`path.run_id: Input should be a valid UUID, ...`, in the Rust `uuid` parser's words; `command_id` for compute events). |

Every reply on a control-plane route carries an `X-Request-ID` header, and an error body repeats it as `request_id`. The client's `X-Request-Id` is used when it sends one (the CLI does not let `islo api -H` set it, so the echo is read from the source, not verified live). A request without one gets an id derived from its method and path, so replies are reproducible.

A failed request rolls the world back. A write attempt still counts toward deterministic IDs and times. The key exchange is a read. The service has no call-log API.

## Seed format

`POST /_doubleagent/seed` accepts an Islo world directly and returns its isolated run ID/token. A world is a JSON object with:

| Key | Holds |
| --- | --- |
| `id` | A nonempty string, required. Part of every minted id. |
| `now` | The clock, an ISO timestamp (default `2026-01-01T00:00:00Z`). |
| `factories` | Objects with `id` and `key` (and `name`, `status`, ...). |
| `lines`, `line_runs`, `jobs`, `job_runs` | As in `fixtures/example.json`. A line run with `line_name: null` is a tenant agent chat (the chat eval seeds one per item): it is readable by id with `line_version_id` and `line_version` null, as web-api's `LineRunDetail` sends them, and never listed. The `islo` 0.94 CLI's run struct requires a line, so `factory line-run status` and `stages` on a chat print `Invalid response from server.` against this service and, by the same source, against the real API; `factory line-run events` and `islo api` read it. |
| `agents` | Optional. Objects with a nonempty `id`, `factory_id` and `name` (unique within its factory), a `type` of `prompt`, `script` or `decision`, an optional `created_at` (the sort key), and the recorded `agent-list` keys for their type: `description`, `icon`, `color`, `machine`, and `harness`, `model`, `model_provider`, `prompt`, `effort`, `knowledge`, `skills`, `mcp` (prompt), `commands` (script) or `model`, `questions` (decision). A world without the key does not model Agents, so both agents routes are a gap (`404`, `kind: unsupported`) there, never an empty list. |
| `command_events` | An object from step command id to its `job event` result. |
| `sandboxes` | Optional objects with a `name`, for `islo status`. |
| `questions_actor` | Optional. `"manager"` lets `questions` record the question (the path kept from review); anything else, or no key, is the CLI caller the real API refuses with a 403. |

The output of each route is the world object projected onto the key skeleton of a recorded real CLI output (`islo/shapes.json`, copied from `delegator-eval/fixtures/shapes` by `scripts/sync_islo_shapes.py`; `--check --recorded PATH` fails when it is stale), so key names and nesting are the real ones whatever the world leaves out. A key the world sets to `null` stays `null`, a key it leaves out gets a typed default, and a `manifest` is served as the world wrote it (the CLI prints manifests unchanged, and the real API omits the keys a manifest does not use).

A bad world is a `422` that says why and seeds nothing.

## State

The service changes the run's copy of the world; the seed is never touched. Ids and times of new objects are a pure function of the world id, the number of Islo write attempts before the call, the method, the path and the body, so the same world and calls give the same answers. A line run started by `factory line run` is `pending`; `steer`, `stop` and `retry` add events and move its status, and `ask` adds an event. A job run started by `job run` shows `running` until it has been fetched once, then `succeeded`, so `job run --watch` ends; a running job run that the world supplies stays running until stopped.

### Control bodies

`ask`, `stop`, `steer` and `retry` check their JSON body as web-api's models do (`islo/bodies.py`), before the run is looked up: a field it does not know is `Extra inputs are not permitted`, a wrong type is pydantic's wording (`reason: Input should be a valid string`), a missing `stage_name` or `message` is `Field required`, and the problems are joined as `loc: message; ...` in a `422` `VALIDATION_ERROR` hint. A body that is not an object is `Input should be a valid dictionary or object to extract fields from`. `stop` of a stopped run answers `202` again with no new event; of a failed run it is a `409`; `skip_current_stage` is a `422` ("Only a manager can explicitly skip the current stage") after the lookup. `steer` takes a stopped or failed run and runs the named stage again (its row goes back to `running`); a pending or running run is a `409` ("Line run is still executing, so it has no control window to steer into", hint "Stop the run first, then steer it.") and a stage the line does not have is a `422` (`Line stage 'X' not found`). `retry` needs a failed stage, else a `409`. The fake has no clock: a restarted run stays `running` until the world or a call changes it, and `steer` params are not checked against the job.

A `line run` start with a param the line does not declare is a `422` hint `unknown run params: X`, a missing required one `missing required run param: X`. The declared params are the first stage's own and the job params the trigger's inputs feed. Types are not checked.

### Ask

`ask` follows web-api's `ask_line_manager` at the ref `delegator-eval/WEB_API_REF` pins (`src/factory/services/messages.py`), because a real ask starts a Manager turn and was never run live. After the body check and the run lookup (unknown run: `404 RESOURCE_NOT_FOUND`), only a cancelled run is refused: `409 INVALID_REQUEST` "Line run ID for line 'LINE' is cancelled", hint "Start a new run of 'LINE'; do not ask this run.", where LINE is `tenant agent chat` for a run with no line. Any other status, succeeded and failed included, takes the message: a `user_message` event `{text, channel: "api", origin?}` (web-api's `UserMessagePayload`), and the reply is `202` with the run. The Manager turn the real API starts is not modelled, so the run keeps its status.

### Questions

`POST .../questions` is refused to a caller with the CLI's credentials, as the real API refuses it: the body is checked first (422, or 400 for a string question), then the run is looked up (404), then the actor check gives `403 ACCESS_DENIED` ("Only the current job sandbox on this line run can ask a question", hint "Ask from the sandbox of a running job on this line run.") whatever the run's state. This was measured against the real tenant (the eval repository's `doubleagent/docs/islo-qa-writes.md`). The rest of this section is the persistence path kept from review, not reachable by CLI callers: it runs only when the world sets `questions_actor: "manager"`, which the tests that pin it do. It follows web-api's `ask_question` at the ref `delegator-eval/WEB_API_REF` pins (`src/line_conversation/services/questions.py`). The body is validated as `LineRunQuestionCreate`: `questions` is 1 to 10 objects, each a `single_choice` or `multi_choice` question with a nonempty `id` and `prompt`, 1 to 8 `options` (nonempty `id` and `label`, optional `selected` and `recommended`), and optional `required`; `stage_name`, `briefing` (trimmed, 1 to 4000 characters), `attempted` and `findings` are optional, and any other key is refused. Unique question ids, unique option ids and at most one selected option on a `single_choice` are checked. A bad body is a `422` `VALIDATION_ERROR` whose `hint` lists `loc: message` problems joined by `; ` in pydantic's words, or a `400` `INVALID_INPUT` for the old string-question format; the body is checked before the run is looked up, and a failed call changes nothing. `tests/test_islo.py` pins the wording, and it was checked against the pydantic models themselves on 150,000 generated bodies.

A good body records a `question_asked` event on the run, whose payload is `{actor, questions, stage_name, briefing}` as web-api writes it (default flags left out; `attempted` and `findings` folded into `briefing`). The caller is the run's manager, the only caller that can ask from outside a job sandbox, so `actor` is `{"kind": "manager", "workflow_run_id": ID}` with an id derived from the run. A pending or running run of a line then stops: its status becomes `stopped` and a `stopped` event follows whose payload is `{reason: "Awaiting an answer", triggered_by: "manual", manager_name: null, manager_session_id: null, actor, completed_at}`. A stopped, succeeded or failed run keeps its status, as web-api's `only_if_active` stop does, and still records the question. A cancelled run of a line is a `409` `Line run is cancelled`.

A tenant agent chat, a run with `line_name: null`, differs in three ways, each from the same source (`ask_question` stops a run only when `run.line_id is not None`; `controllable_line_run_for_update(..., allow_conversation=True)` returns a run with no line before the cancelled check; `record_line_question` raises `ValidationError("Tenant agent chats have no stages")`): it keeps its status and gets no `stopped` event, a cancelled chat still records the question, and a `stage_name` is a `422 VALIDATION_ERROR` with the hint `Tenant agent chats have no stages`, after the 404 and 403 checks and before anything is recorded. Asking the same questions again returns the first event and records nothing new (web-api's idempotency key), though a run steered back to running stops again. The reply is `201` with a `QuestionItem`: `id` is the event id, `at` its time, and `questions` hold every field filled in. A later `line-run status` shows the new status and `line-run events` the two events, in order.

The fake gives the time of the question and of the stop the same value, and the run's `waiting_for_answer` and `open_question` fields (which the recorded CLI output does not carry) are not modelled.

## Check against the real CLI

`scripts/islo_cli_check/` builds the CLI and replays all 25 factory-plane routes plus `islo status` against a real server, and checks that an endpoint outside the service (`islo api /users/me`) is an Islo 404 logged `unsupported`, both after the key exchange and with a session token as `ISLO_API_KEY`, and that a valid question is refused (403) and an invalid one is a 422, as above. It is slow and not part of `pytest`:

```sh
scripts/islo_cli_check/run.sh
```

See its README paragraph in [the DoubleAgent README](../README.md#check-the-real-islo-cli).

### Tenant-chat contract tests

`contract/islo_chat/` holds one test file per tenant-chat scenario (S1 to S8 of ISL-2882). Each test runs the real `islo` CLI (`ISLO_BIN`, else `islo` on `PATH`) and is the same for both targets: `fake` seeds this service over HTTP through a local gateway-header injector, and `real` uses the sandbox's ambient Islo identity and `ISLO_FACTORY`. The tests find their runs, lines and Agents through the CLI, so the read scenarios (S3 to S6) hold on a real tenant. Write tests (questions, `ask`, `line run`) and the chat-run read fail closed with `WRITE_NOT_APPROVED` on `real` unless an approval names scratch objects (`DA_CONTRACT_WRITE_APPROVAL` and the `DA_CONTRACT_*` names in `conftest.py`). They are outside `testpaths` because CI has no `islo` binary:

```sh
DA_CONTRACT_TARGET=fake uv run --frozen python -m pytest contract/islo_chat -q
DA_CONTRACT_TARGET=real uv run --frozen python -m pytest contract/islo_chat -q --assert=plain --tb=line
```

Use `--assert=plain --tb=line` on `real`, so a failure prints the test's own message and not tenant values.

Each test declares its grounding with a `grounding` marker; select with `-m grounding_live` or `-m grounding_source`.

| Grounding | Tests | Evidence |
| --- | --- | --- |
| live, read-only | S3, S4, S5 (run read, failed run, unknown and job-run id, non-UUID id), S6 | Passed against the real control plane with the ambient sandbox identity. |
| live, approved scratch writes | S8 (both), S7 unknown run | Passed in a scratch Factory created for ISL-2882 under a per-run write approval; nothing else written. |
| source (accepted by the run owner) | S1, S2 (all cases), S5 chat run, S7 running-run ask and cancelled-run `409` | Not tested live: a sandbox principal cannot create a tenant chat (`POST /agent-chats` is `401`), no client path holds a run in `running` without a Machine stage, and none sets a run to `cancelled`. Expectations come from web-api at `331561f` (cited in each test's marker: `ask_question`, `record_line_question`, `controllable_line_run_for_update`, `LineRunQuestionCreate`, `_line_run_detail`, `ask_line_manager`, `_open_line_run_for_ask`, `ask_block` and the routers' `201`/`202`). On `real` these still fail closed with `WRITE_NOT_APPROVED`; they are never skipped. |

## `islo status`

`islo status [NAME]` reads integrations, the plan, compute regions and sandboxes. The answer is a fixed invented tenant: org `acme-evals`, plan `team`, GitHub connected at tenant level, Linear and Slack not. The one compute region is `default`, whose `api_url` and `ws_url` are this DoubleAgent, so the CLI's compute-plane calls come back here. Sandboxes come from the world's `sandboxes` (none by default); `status NAME` also reads that sandbox's shares, a bare array that is empty unless the sandbox lists `shares`. All of it is read-only, and the session token expires ten years after the world's `now`.
