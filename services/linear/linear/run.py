"""Validated Linear world, deterministic UUIDs and frozen timestamps."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid5

from doubleagent_sdk import BadRequest

from linear.errors import missing

COLLECTIONS = ("teams", "users", "projects", "states", "labels", "issues", "comments")
NAMESPACE = UUID("d5b9e5e9-b59a-4efb-9aa4-c77ae1bd8ab9")
REQUIRED = {
    "teams": ("key", "name", "defaultStateId"),
    "users": ("name",),
    "projects": ("name",),
    "states": ("teamId", "name", "type"),
    "labels": ("name",),
    "issues": ("title", "teamId", "stateId"),
    "comments": ("body", "issueId"),
}
RELATIONS = {
    "teams": {"defaultStateId": "states"},
    "states": {"teamId": "teams"},
    "issues": {"teamId": "teams", "stateId": "states", "creatorId": "users", "assigneeId": "users", "projectId": "projects", "parentId": "issues"},
    "comments": {"issueId": "issues", "userId": "users", "parentId": "comments"},
}


def iso(text):
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def validate(world):
    def require(ok, message):
        if not ok:
            raise BadRequest("linear world: " + message)

    require(isinstance(world, dict), "must be an object")
    require(isinstance(world.get("id"), str) and bool(world["id"]), "needs a nonempty id")
    try:
        iso(world["now"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise BadRequest("linear world needs an ISO now timestamp") from None
    indexes, used = {}, set()
    for key in COLLECTIONS:
        rows = world.get(key, [])
        require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), f"{key} must be an array of objects")
        indexes[key] = {}
        for row in rows:
            uid = row.get("id")
            try:
                require(str(UUID(uid)) == uid, f"{key} ids must be canonical UUID strings")
            except (ValueError, TypeError, AttributeError):
                raise BadRequest(f"linear world: {key} ids must be UUID strings") from None
            require(uid not in used, "ids must be unique")
            used.add(uid)
            indexes[key][uid] = row
            for field in REQUIRED[key]:
                require(isinstance(row.get(field), str) and bool(row[field]), f"{key}.{field} must be a nonempty string")
            for field in ("createdAt", "updatedAt"):
                if field in row:
                    try:
                        iso(row[field])
                    except (ValueError, TypeError, AttributeError):
                        raise BadRequest(f"linear world: {key}.{field} must be an ISO timestamp") from None
    require(world.get("urlKey") is None or isinstance(world["urlKey"], str) and bool(world["urlKey"]), "urlKey must be a nonempty string")
    require(isinstance(world.get("viewerId"), str) and world["viewerId"] in indexes["users"], "viewerId must name a user")
    require(len({t["key"] for t in indexes["teams"].values()}) == len(indexes["teams"]), "team keys must be unique")
    numbers = set()
    for collection, relations in RELATIONS.items():
        for row in indexes[collection].values():
            for field, target in relations.items():
                uid = row.get(field)
                require(uid is None or isinstance(uid, str) and uid in indexes[target], f"{collection}.{field} must reference {target}")
    for team in indexes["teams"].values():
        require(indexes["states"][team["defaultStateId"]]["teamId"] == team["id"], "default state must belong to its team")
    for issue in indexes["issues"].values():
        number = issue.get("number")
        require(type(number) is int and number > 0, "issue number must be a positive integer")
        pair = (issue["teamId"], number)
        require(pair not in numbers, "issue numbers must be unique within a team")
        numbers.add(pair)
        require(indexes["states"][issue["stateId"]]["teamId"] == issue["teamId"], "issue state must belong to its team")
        labels = issue.get("labelIds", [])
        require(isinstance(labels, list) and all(isinstance(label, str) and label in indexes["labels"] for label in labels), "labelIds must reference labels")
        require(issue.get("description") is None or isinstance(issue["description"], str), "issue description must be a string or null")
    for comment in indexes["comments"].values():
        if comment.get("parentId"):
            parent = indexes["comments"][comment["parentId"]]
            require(parent["issueId"] == comment["issueId"] and not parent.get("parentId"), "comment parent must be a root on the same issue")
    for collection in ("issues", "comments"):
        for row in indexes[collection].values():
            seen = set()
            while row:
                require(row["id"] not in seen, f"{collection} parent cycle")
                seen.add(row["id"])
                row = indexes[collection].get(row.get("parentId"))


class LinearRun:
    def __init__(self, run):
        self.core = run
        self.world_id = run.world["id"]
        self.begin()
        self.counter = 0  # deliberately outside the rollback snapshot: failed ids are never reused
        self.creation_order = {}
        self.world["now"] = iso(self.world["now"])
        self.world.setdefault("lastSyncId", 0)
        self.issue_numbers = {team["id"]: max((issue["number"] for issue in self.world["issues"] if issue["teamId"] == team["id"]), default=0) + 1 for team in self.world["teams"]}
        for key in COLLECTIONS:
            for row in self.world.setdefault(key, []):
                row.update({field: iso(row[field]) for field in ("createdAt", "updatedAt") if field in row})
        for key in ("issues", "comments"):
            for row in self.world[key]:
                row.setdefault("createdAt", self.world["now"])
                row.setdefault("updatedAt", row["createdAt"])

    @property
    def world(self):
        # SDK rollback replaces run.world; never keep a stale reference to it.
        return self.core.world

    def begin(self):
        self.base_url = self.core.base_url
        self.write = False
        self.route = None
        self.effect = None
        self.gaps = []
        self.body = None

    def get(self, collection, uid):
        uid = uid.lower() if isinstance(uid, str) else uid
        return next((row for row in self.world[collection] if row["id"] == uid), None)

    def need(self, collection, uid, kind):
        row = self.get(collection, uid)
        if row is None:
            raise missing(kind)
        return row

    def lookup(self, collection, kind, key, alias):
        key = key.lower() if isinstance(key, str) else key
        row = self.get(collection, key) or next((row for row in self.world[collection] if alias(row).lower() == key), None)
        if row is None:
            raise missing(kind)
        return row

    def issue(self, key):
        return self.lookup("issues", "Issue", key, self.identifier)

    def identifier(self, issue):
        return f"{self.get('teams', issue['teamId'])['key']}-{issue['number']}"

    def uid(self):
        while True:
            self.counter += 1
            uid = str(uuid5(NAMESPACE, f"{self.world_id}:{self.counter}"))
            if not any(self.get(key, uid) for key in COLLECTIONS):
                self.creation_order[uid] = self.counter
                return uid

    def issue_number(self, team_id):
        number = self.issue_numbers[team_id]
        self.issue_numbers[team_id] += 1
        return number

    def order(self, row):
        return row.get("createdAt", ""), self.creation_order.get(row["id"], 0), row["id"]

    def effect_for(self, operation, row):
        if self.effect is None:
            self.effect = {"operations": []}
        self.effect["operations"].append({"operation": operation, **row})
