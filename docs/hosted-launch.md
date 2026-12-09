# Hosted launch

`doubleagent start` can run services inside a sandbox that has no network and
no package registry, behind a gateway that routes a public host to each
service. A runner starts every service with one command and reads the result
back with `doubleagent status --json`.

```bash
doubleagent start \
  --local services/linear --local services/islo --local services/github \
  --port 18101 --bind 127.0.0.1 \
  --offline --clean-env --pass-env DA_GIT_ROOT --pass-env DA_OBJECT_ROOT \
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
| `--offline` | Never touches the network: no registry fetch, no `mise install`, and `UV_OFFLINE=1`, `UV_NO_SYNC=1`, `UV_PYTHON_DOWNLOADS=never`. A `uv` service needs a prepared `.venv`, otherwise start fails and says to run `uv sync --frozen`. |
| `--clean-env` | Starts services with an empty environment plus `PATH`, `HOME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TMPDIR`, `TZ`, `UV_CACHE_DIR`, `UV_PROJECT_ENVIRONMENT`, `UV_PYTHON`. Add more with `--pass-env NAME` (repeatable). The service's own `server.env` and the launcher variables above are always applied. |
| `--log-dir DIR` | Service output goes to `DIR/<name>.log` (mode `0600`, append). On a failed start the tail is printed. |

Services run in their own session, so they keep running after the launching
command or its process group ends. If any service fails its health check, the
services this invocation already started are stopped and the command exits
with an error that includes the log tail.

With a control token, `reset` and `seed` send `X-Doubleagent-Control-Token`
automatically.

## `doubleagent status --json`

```json
{"cli_version": "0.1.0",
 "services": [{"name": "linear", "version": "1.0", "url": "http://127.0.0.1:18101",
               "port": 18101, "pid": 123, "started_at": "...", "healthy": true}]}
```

`version` is read from the service's `service.yaml`. The output never contains
the control token or the token file path, so it is safe to record in a run
manifest.

## Getting code into the sandbox

The CLI takes a local path and does not fetch anything in offline mode. The
service directory must therefore already contain a working environment:

1. On a networked build step, run `uv sync --frozen` in each Python service.
2. Put the result in the sandbox snapshot at its final path. Virtualenvs are not
   relocatable, so a per-run upload only works if it is extracted to the same
   path the environment was built at.
3. At run time, start offline.

What belongs to the runner and not the CLI: creating the unprivileged user,
writing the token file, the credential scan, and choosing public hosts.
