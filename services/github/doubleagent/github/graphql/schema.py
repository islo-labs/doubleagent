"""The pinned GitHub GraphQL schema."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from graphql import build_schema


@lru_cache(maxsize=1)
def schema():
    # GitHub publishes deprecations that graphql-core's schema validator rejects.
    return build_schema((Path(__file__).parent.parent / "schema.graphql").read_text(), assume_valid=True)
