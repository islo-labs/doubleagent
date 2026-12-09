"""Synthetic Linear seed: ids deliberately have the same UUID format as Linear's."""

import json

TEAM = "10000000-0000-4000-8000-000000000001"
USER = "20000000-0000-4000-8000-000000000001"
PROJECT = "30000000-0000-4000-8000-000000000001"
TODO = "40000000-0000-4000-8000-000000000001"
DONE = "40000000-0000-4000-8000-000000000002"
STARTED = "40000000-0000-4000-8000-000000000003"
CANCELED = "40000000-0000-4000-8000-000000000004"
BACKLOG = "40000000-0000-4000-8000-000000000005"
ISSUE = "50000000-0000-4000-8000-000000000001"
OTHER = "50000000-0000-4000-8000-000000000002"
COMMENT = "60000000-0000-4000-8000-000000000001"
LABEL = "70000000-0000-4000-8000-000000000001"
NOW = "2026-01-01T00:00:00.000Z"


def build():
    return {
        "id": "acme-linear",
        "now": NOW,
        "viewerId": USER,
        "teams": [{"id": TEAM, "key": "ACME", "name": "Acme", "defaultStateId": BACKLOG}],
        "users": [{"id": USER, "name": "Alice"}],
        "projects": [{"id": PROJECT, "name": "Widgets"}],
        "states": [
            {"id": TODO, "teamId": TEAM, "name": "Todo", "type": "unstarted"},
            {"id": DONE, "teamId": TEAM, "name": "Done", "type": "completed"},
            {"id": STARTED, "teamId": TEAM, "name": "In Progress", "type": "started"},
            {"id": CANCELED, "teamId": TEAM, "name": "Canceled", "type": "canceled"},
            {"id": BACKLOG, "teamId": TEAM, "name": "Backlog", "type": "backlog"},
        ],
        "labels": [{"id": LABEL, "name": "bug"}],
        "issues": [
            {
                "id": ISSUE,
                "number": 1,
                "teamId": TEAM,
                "stateId": TODO,
                "title": "Fix widgets",
                "description": "A synthetic task",
                "creatorId": USER,
                "assigneeId": USER,
                "projectId": PROJECT,
                "labelIds": [LABEL],
            },
            {"id": OTHER, "number": 2, "teamId": TEAM, "stateId": TODO, "title": "Read widgets", "creatorId": USER},
        ],
        "comments": [{"id": COMMENT, "issueId": ISSUE, "userId": USER, "body": "Investigating widgets"}],
    }


def lettered(uid):
    return uid[0] + "abcdef0" + uid[8:]


def build_lettered():
    text = json.dumps(build())
    for uid in (TEAM, USER, PROJECT, TODO, DONE, STARTED, CANCELED, BACKLOG, ISSUE, OTHER, COMMENT, LABEL):
        text = text.replace(uid, lettered(uid))
    return json.loads(text)
