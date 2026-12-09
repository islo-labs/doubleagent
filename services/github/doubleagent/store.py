"""Git subprocess helpers; shared request/error types come from the SDK."""

import subprocess
from pathlib import Path

from doubleagent_sdk import BadRequest, Gap, Reply, Run  # noqa: F401


def git_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": "/dev/null",
    }


def command(argv: list[str], home: Path, data: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
    try:
        done = subprocess.run(argv, input=data, capture_output=True, timeout=60, env=git_env(home) | (env or {}))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Gap("git operation unavailable") from exc
    if done.returncode:
        raise Gap(done.stderr.decode(errors="replace")[:500])
    return done.stdout
