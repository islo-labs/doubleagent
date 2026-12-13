# Hosted launch

`doubleagent start` can run services behind a gateway that routes a public host
to each service. A runner starts every service with one command and reads the
result back with `doubleagent status --json`.

```bash
doubleagent start \
  --local services/linear --local services/islo --local services/github \
  --port 18101 --bind 127.0.0.1 \
  --hosted --control-token-file /run/da/control-token \
  --base-url linear=https://linear.example.test \
  --base-url islo=https://islo.example.test \
  --base-url github=https://github.example.test \
  --log-dir /var/log/da
```

Services get consecutive ports starting at `--port`, in the order given.

## Flags

| Flag | Effect |
| --- | --- |
| `--local PATH` | Service directory. Repeatable. Without it, services come from the registry. |
| `--bind HOST` | Address the service listens on (`DA_HOST`). Default is the SDK default. |
| `--base-url [NAME=]URL` | Public origin the service advertises (`DA_BASE_URL`). A bare URL is accepted for a single service; otherwise use `NAME=URL`. Must be an `http(s)` origin with no userinfo, path, query or fragment. |
| `--hosted` | Sets `DA_HOSTED=true`. Requires `--control-token-file` and a base URL for every service. |
| `--control-token-file PATH` | File holding the control token. It must be mode `0600` and non-empty. The token is passed to services as `DA_CONTROL_TOKEN`, never as an argument, and never written to state, logs or output. |
| `--log-dir DIR` | Service output goes to `DIR/<name>.log` (mode `0600`, append). On a failed start the tail is printed. |

Services run in their own session, so they keep running after the launching
command or its process group ends. If any service fails its health check, the
services this invocation already started are stopped and the command exits
with an error that includes the log tail.

With a control token, `reset` and `seed` send `X-Doubleagent-Control-Token`
automatically.

## Resetting a run

Services with `runs: true` in `service.yaml` (including Linear, Islo and GitHub)
isolate their state by run. Fixture seeding prints the returned run ID alongside
any seeded counts:

```bash
doubleagent seed linear services/linear/fixtures/example.json
# ✓ Seeded linear
#   Run ID: <returned-run-id>
doubleagent reset linear --run-id <returned-run-id>
```

Reset sends `{"run_id":"<returned-run-id>"}` to `/_doubleagent/reset`, removing
only that run; other runs remain untouched. Omitting `--run-id` for a service
that isolates runs exits with `this service isolates runs; pass --run-id`
before sending a reset request. Empty or whitespace-only IDs are rejected.
Services without run isolation keep the existing `doubleagent reset <service>`
behavior. With no service names, reset targets all running services; `--run-id`
applies to each target, and is required if any target isolates runs.

## `doubleagent status --json`

```json
{"cli_version": "0.1.0",
 "services": [{"name": "linear", "version": "1.0", "url": "http://127.0.0.1:18101",
               "port": 18101, "pid": 123, "started_at": "...", "healthy": true}]}
```

`version` is read from the service's `service.yaml`. The output never contains
the control token or the token file path, so it is safe to record in a run
manifest.

## Not covered

The CLI does not create users, write the token file, scan for credentials or
choose public hosts. Those belong to the runner. It also does not change how
dependencies are installed: `start` still runs `mise install` and `uv run`, so
the host needs network access the first time.
