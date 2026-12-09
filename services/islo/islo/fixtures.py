"""Frozen synthetic service fixture; eval dataset/world builders remain in islo-evals."""

import json
from pathlib import Path

WIDGETS, PIPELINE = "30000000-0000-4000-8000-000000000002", "30000000-0000-4000-8000-000000000003"
RUNNING_JOB_RUN = "50000000-0000-4000-8000-0000000029ff"
COLLECTIONS = ("factories", "lines", "line_runs", "jobs", "job_runs")
REVIEWER, ENGINEER, LINTER = "60000000-0000-4000-8000-000000000001", "60000000-0000-4000-8000-000000000002", "60000000-0000-4000-8000-000000000003"


def build():
    source = Path(__file__).resolve().parents[1] / "fixtures" / "example.json"
    packaged = Path(__file__).with_name("example.json")
    return json.loads((source if source.is_file() else packaged).read_text())


def run_id(world, suffix):
    return next(r["id"] for r in world["line_runs"] if r["id"].endswith(suffix))
