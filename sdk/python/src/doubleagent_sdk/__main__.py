"""Generate a working service using the SDK's bundled template."""

import argparse
import re
from importlib.resources import files
from pathlib import Path


def scaffold(destination: Path, name: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        raise ValueError("name must contain lowercase letters, digits, underscores or hyphens")
    destination.mkdir(parents=True, exist_ok=False)

    def copy_tree(source, target):
        for entry in source.iterdir():
            if entry.is_dir():
                child = target / entry.name
                child.mkdir()
                copy_tree(entry, child)
            elif entry.name.endswith(".tmpl"):
                text = entry.read_text(encoding="utf-8")
                (target / entry.name[:-5]).write_text(
                    text.replace("{{NAME}}", name).replace("{{ENV_NAME}}", name.upper()),
                    encoding="utf-8",
                )

    copy_tree(files("doubleagent_sdk").joinpath("templates"), destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="create a fake from the Python SDK template")
    new.add_argument("destination", type=Path)
    new.add_argument("--name", required=True)
    args = parser.parse_args()
    try:
        scaffold(args.destination, args.name)
    except (ValueError, FileExistsError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
