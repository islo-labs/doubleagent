"""Print the REST route table, or rewrite it in docs/api.md.

python scripts/list_routes.py            # print the table
python scripts/list_routes.py --write    # update docs/api.md between its markers
python scripts/list_routes.py --check    # exit 1 when docs/api.md is out of date
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from doubleagent.github.rest import route_table

ROOT = Path(__file__).resolve().parent.parent


DOCS = ROOT / "docs" / "api.md"
BLOCK = re.compile(r"(<!-- routes:start -->\n).*?(<!-- routes:end -->)", re.DOTALL)


def render(text: str) -> str:
    if not BLOCK.search(text):
        raise SystemExit("docs/api.md has no routes:start / routes:end markers")
    return BLOCK.sub(lambda match: match.group(1) + route_table() + "\n" + match.group(2), text)


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "--print"
    if mode == "--print":
        print(route_table())
        return 0
    current = DOCS.read_text()
    updated = render(current)
    if mode == "--check":
        if updated != current:
            print("docs/api.md route table is out of date; run: python scripts/list_routes.py --write", file=sys.stderr)
            return 1
        return 0
    if mode == "--write":
        DOCS.write_text(updated)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
