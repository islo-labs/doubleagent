"""Reading refs, commits and tags out of a repository's git history."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from doubleagent.github.rest.common import _html, _url
from doubleagent.store import Gap


def _git_ref(run, full_name, ref):
    # Resolve a single object expression, never an option or arbitrary revision program.
    if not isinstance(ref, str) or not ref or ref.startswith("-") or any(c in ref for c in "\x00\r\n"):
        raise Gap()
    return run.git(full_name, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()


def _branch_sha(run, repo, full_name, ref):
    if repo.get("git"):
        return _git_ref(run, full_name, ref)
    for pull in repo.get("pulls", {}).values():
        for side in ("head", "base"):
            if pull.get(side, {}).get("ref") == ref:
                return pull[side]["sha"]
    raise Gap()


def _git_commit(run, full_name, ref):
    sha = _git_ref(run, full_name, ref)
    raw = run.git(full_name, "show", "-s", "--format=%H%n%T%n%P%n%an%n%ae%n%aI%n%cn%n%ce%n%cI%n%B", sha).decode()
    fields = raw.split("\n", 9)
    if len(fields) != 10:
        raise Gap()
    sha, tree, parents, an, ae, ad, cn, ce, cd, message = fields
    author = {"name": an, "email": ae, "date": ad}
    committer = {"name": cn, "email": ce, "date": cd}
    url = _url(run, full_name, f"/commits/{sha}")
    return {
        "sha": sha,
        "node_id": f"C_{sha}",
        "url": url,
        "html_url": _html(run, full_name, f"/commit/{sha}"),
        "comments_url": url + "/comments",
        "author": None,
        "committer": None,
        "commit": {
            "author": author,
            "committer": committer,
            "message": message.rstrip("\n"),
            "tree": {"sha": tree, "url": _url(run, full_name, f"/git/trees/{tree}")},
            "url": _url(run, full_name, f"/git/commits/{sha}"),
            "comment_count": 0,
            "verification": {"verified": False, "reason": "unsigned", "signature": None, "payload": None, "verified_at": None},
        },
        "parents": [{"sha": p, "url": _url(run, full_name, f"/commits/{p}"), "html_url": _html(run, full_name, f"/commit/{p}")} for p in parents.split()],
    }


def _refs(run, full_name, prefix):
    raw = run.git(full_name, "for-each-ref", "--format=%(refname:short)\t%(objectname)", prefix).decode()
    return [line.split("\t") for line in raw.splitlines() if line]


def _ref_object(run, full_name, ref, sha):
    try:
        kind = run.git(full_name, "cat-file", "-t", sha).decode().strip()  # an annotated tag points at a tag object
    except Gap:
        kind = "commit"
    return {
        "ref": ref,
        "node_id": f"REF_{sha[:12]}_{ref}",
        "url": _url(run, full_name, f"/git/{ref}"),
        "object": {"sha": sha, "type": kind, "url": _url(run, full_name, f"/git/{'tags' if kind == 'tag' else 'commits'}/{sha}")},
    }


def _tag_view(run, full_name, sha):
    """An annotated tag object: tagger, message and the object it points at."""
    if run.git(full_name, "cat-file", "-t", sha).decode().strip() != "tag":
        raise Gap()
    raw = run.git(full_name, "cat-file", "-p", sha).decode()
    head, _, message = raw.partition("\n\n")
    fields = dict(line.split(" ", 1) for line in head.splitlines() if " " in line)
    tagger = re.match(r"(.*) <(.*)> (\d+) ([+-]\d{4})", fields.get("tagger", ""))
    when = datetime.fromtimestamp(int(tagger[3]), UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if tagger else run.world["now"]
    target = fields["object"]
    return {
        "node_id": f"TAG_{sha[:12]}",
        "tag": fields.get("tag", ""),
        "sha": sha,
        "url": _url(run, full_name, f"/git/tags/{sha}"),
        "message": message,
        "tagger": {"name": tagger[1], "email": tagger[2], "date": when} if tagger else None,
        "object": {"sha": target, "type": fields.get("type", "commit"), "url": _url(run, full_name, f"/git/commits/{target}")},
        "verification": {"verified": False, "reason": "unsigned", "signature": None, "payload": None, "verified_at": None},
    }


def _full_ref(ref):
    return ref if ref.startswith("refs/") else "refs/" + ref


def _existing_ref(run, full_name, ref):
    found = dict((full, sha) for full, sha in (line.split("\t") for line in run.git(full_name, "for-each-ref", "--format=%(refname)\t%(objectname)").decode().splitlines() if line))
    return found.get(ref)
