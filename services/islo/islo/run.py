"""Islo's view of a run: the world's collections, and the ids and times new objects get."""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

from doubleagent_sdk import Run

NAMESPACE = uuid.UUID("5d0f7a7e-2760-4c1e-9a55-1c0ffee02760")
COLLECTIONS = ("factories", "lines", "line_runs", "jobs", "job_runs", "sandboxes")


class IsloRun:
    def __init__(self, run: Run):
        self.core = run
        self.world_id = run.world.get("id")
        self.position = 0
        self.reads = Counter()
        self.begin()
        for key in COLLECTIONS:
            self.world.setdefault(key, [])
        self.world.setdefault("command_events", {})
        self.world.setdefault("now", "2026-01-01T00:00:00Z")

    @property
    def world(self):
        return self.core.world

    @property
    def token(self):
        return self.core.token

    @property
    def base_url(self):
        return self.core.base_url

    def begin(self):
        self.route = None
        self.effect = None
        self.body = None
        self.write = False

    def reads_of(self, run_id: str) -> int:
        return self.reads[run_id]

    def uid(self, *parts: object) -> str:
        return str(uuid.uuid5(NAMESPACE, "|".join([str(self.world_id), *map(str, parts)])))

    def instant(self, extra: int = 0) -> datetime:
        base = datetime.fromisoformat(str(self.world["now"]).replace("Z", "+00:00"))
        return (base + timedelta(seconds=extra)).astimezone(UTC)

    def now(self, extra: int = 0) -> str:
        return self.instant(self.position + extra).isoformat()
