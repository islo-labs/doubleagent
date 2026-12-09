"""Standalone GitHub service; plain HTTP and run selection use the shared SDK."""

import argparse
import os
from pathlib import Path

from doubleagent_sdk import serve

from doubleagent.github.service import GitHub


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--object-root", type=Path, default=Path(os.environ.get("DA_OBJECT_ROOT", "/data/objects")))
    parser.add_argument("--git-root", type=Path, default=Path(os.environ.get("DA_GIT_ROOT", "/data/git")))
    args, remaining = parser.parse_known_args()
    if "--help" in remaining or "-h" in remaining:
        print("GitHub storage options: --object-root PATH, --git-root PATH (DA_OBJECT_ROOT / DA_GIT_ROOT)")
    serve(GitHub(args.object_root, args.git_root), remaining)


if __name__ == "__main__":
    main()
