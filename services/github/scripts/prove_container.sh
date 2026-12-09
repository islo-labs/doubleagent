#!/bin/sh
# Build and prove the deployed SDK front, using only synthetic fixture data.
set -eu
cd "$(dirname "$0")/../../.."
DA_PROOF_PORT=${DA_PROOF_PORT:-18440}
export DA_PROOF_PORT
DA_CONTROL_TOKEN=github-container-proof
export DA_CONTROL_TOKEN
image=doubleagent-github-proof
name="github-proof-$$"
docker build -f services/github/Dockerfile --target runtime -t "$image" .
container=$(docker run --rm -d --name "$name" --read-only --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  -e DA_CONTROL_TOKEN -p 127.0.0.1::8080 "$image" \
  --git-root /opt/fixture/git --object-root /opt/fixture/objects --base-url "https://localhost:$DA_PROOF_PORT")
trap 'docker stop "$container" >/dev/null' EXIT INT TERM
port=$(docker port "$container" 8080/tcp | sed 's/.*://')
DA_URL="http://127.0.0.1:$port"
export DA_URL
cd services/github
uv run --frozen python -m scripts.prove_local "$@"
