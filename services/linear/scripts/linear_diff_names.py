#!/usr/bin/env python3
from __future__ import annotations

import json
import os

from linear.router import LIVE_NAMES
from scripts.linear_diff import Side

INTROSPECTION = """{ __schema { types { name
  fields(includeDeprecated: true) { name args(includeDeprecated: true) { name } }
  inputFields(includeDeprecated: true) { name } } } }"""


def main():
    status, reply = Side("live", "api.linear.app", 443, True, os.environ["LINEAR_API_KEY"]).post(INTROSPECTION)
    if status != 200 or "errors" in reply:
        raise SystemExit(f"introspection failed with HTTP {status}")
    names = {}
    for kind in reply["data"]["__schema"]["types"]:
        if kind["name"].startswith("__"):
            continue
        fields = {field["name"]: sorted(arg["name"] for arg in field["args"]) for field in kind["fields"] or []}
        fields.update({field["name"]: [] for field in kind["inputFields"] or []})
        names[kind["name"]] = dict(sorted(fields.items()))
    lines = (f"{json.dumps(name)}:{json.dumps(fields, separators=(',', ':'))}" for name, fields in sorted(names.items()))
    LIVE_NAMES.write_text("{\n" + ",\n".join(lines) + "\n}\n")
    print(f"wrote {len(names)} types to {LIVE_NAMES}")


if __name__ == "__main__":
    main()
