"""Serve the combined synthetic world behind one private share."""

import argparse
import os
from pathlib import Path

from doubleagent_sdk import serve

from dispatcher.service import Dispatcher


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--object-root", type=Path, default=Path(os.environ.get("DA_OBJECT_ROOT", "/data/objects")))
    parser.add_argument("--git-root", type=Path, default=Path(os.environ.get("DA_GIT_ROOT", "/data/git")))
    args, remaining = parser.parse_known_args()
    serve(Dispatcher(args.object_root, args.git_root), remaining)


if __name__ == "__main__":
    main()
