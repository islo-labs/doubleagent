"""GitHub raw-file reads share the REST contents implementation and run state."""

from urllib.parse import unquote

from doubleagent_sdk import Request

from doubleagent.github.rest.contents import read_contents
from doubleagent.github.run import GitHubRun
from doubleagent.store import Gap, Reply


def serve(run: GitHubRun, request: Request) -> Reply:
    if request.method not in ("GET", "HEAD"):
        raise Gap("raw files support GET and HEAD only")
    parts = request.path.split("/", 4)
    if len(parts) != 5 or parts[0] or not all(parts[1:]):
        raise Gap("raw files require owner/repository/ref/path")
    owner, repo, ref, path = (unquote(part) for part in parts[1:])
    full_name = f"{owner}/{repo}"
    run.route = "/{owner}/{repo}/{ref}/{file_path}"
    reply = read_contents(run, run.repo(full_name), full_name, path, {"ref": [ref]}, {"accept": "application/vnd.github.raw"})
    if not isinstance(reply.data, bytes):
        raise Gap("raw path does not name a file with seeded bytes")
    return reply
