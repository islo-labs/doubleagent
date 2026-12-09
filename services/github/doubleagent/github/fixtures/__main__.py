import argparse
from pathlib import Path

from doubleagent.github.fixtures import build

parser = argparse.ArgumentParser(description="Build the synthetic widgets world and shared stores")
parser.add_argument("root", type=Path)
args = parser.parse_args()
build(args.root)
print(args.root / "world.json")
