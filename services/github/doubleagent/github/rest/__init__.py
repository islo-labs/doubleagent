"""REST projections and writes over one run's canonical GitHub objects.

Each module below is one router: it declares its endpoints with ``@route`` / ``@repo_route`` (see
``registry``) next to the helpers only it needs. Importing them here registers every route.
"""

from doubleagent.github.rest import (  # noqa: F401  (imported to register their routes)
    actions,
    checks,
    comments,
    commits,
    contents,
    git_data,
    instance,
    issues,
    labels,
    milestones,
    pulls,
    releases,
    repos,
    reviews,
)
from doubleagent.github.rest.common import public
from doubleagent.github.rest.registry import match_route, route_table, routes, serve

__all__ = ["match_route", "public", "route_table", "routes", "serve"]
