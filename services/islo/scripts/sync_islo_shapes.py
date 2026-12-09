"""Copy the key skeletons the Islo service answers with from the Delegator eval's recorded CLI output.

python scripts/sync_islo_shapes.py --write    # rewrite islo/shapes.json
python scripts/sync_islo_shapes.py --check    # exit 1 when islo/shapes.json differs from the recordings
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "islo" / "shapes.json"
NAMES = (
    "agent-get",
    "agent-list",
    "api-job-run",
    "factory-get",
    "factory-list",
    "job-event-exec",
    "job-get",
    "job-list",
    "job-runs",
    "job-status",
    "line-get",
    "line-list",
    "line-list-tenant",
    "line-run-events",
    "line-run-list-paged",
    "line-run-status",
)


def render(recorded: Path) -> str:
    shapes = {name: json.loads((recorded / f"{name}.json").read_text())["stdout"] for name in NAMES}
    return json.dumps(shapes, indent=1, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--write", action="store_true")
    modes.add_argument("--check", action="store_true")
    parser.add_argument("--recorded", type=Path, required=True, help="directory of recorded CLI shape JSON files")
    args = parser.parse_args(argv)
    mode = "--write" if args.write else "--check"
    text = render(args.recorded)
    if mode == "--write":
        TARGET.write_text(text)
        return 0
    if mode == "--check":
        if TARGET.read_text() != text:
            print("islo/shapes.json is out of date; run: python scripts/sync_islo_shapes.py --write", file=sys.stderr)
            return 1
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
