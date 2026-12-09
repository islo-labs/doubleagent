#!/bin/sh
# ISLO_BIN=/path/to/islo ./run.sh
# Or ISLO_CLI=/path/to/islo-cli ./run.sh to build a checkout first.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
service=$(CDPATH= cd -- "$here/../.." && pwd)
if [ -z "${ISLO_BIN:-}" ]; then
  cli=${ISLO_CLI:?set ISLO_BIN or ISLO_CLI}
  cargo build --manifest-path "$cli/Cargo.toml" --bin islo
  ISLO_BIN="${CARGO_TARGET_DIR:-$cli/target}/debug/islo"
fi
out=${OUT:-$here/out}
mkdir -p "$out"
cd "$service"
uv run --frozen --python 3.12 python -m scripts.islo_cli_check.check --islo "$ISLO_BIN" --out "$out"
