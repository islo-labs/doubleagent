# HTTP and world reference

This standalone GitHub service uses the Python service SDK. Each run owns a lock, a copied world and private temporary bare repositories. REST, GraphQL and git read the same objects. The service imports no eval runner code and never forwards requests to live GitHub.

## Control plane

The shared [service protocol](../../../docs/service-protocol.md) applies. `DA_CONTROL_TOKEN` enables `X-Doubleagent-Control-Token` authentication on every control endpoint; it is optional locally and required with `--hosted`. The listener is plain HTTP; the gateway owns TLS.

| Method | Path | Body | Result |
| --- | --- | --- | --- |
| GET | `/_doubleagent/health` | | `{ "status": "healthy" }` |
| POST | `/_doubleagent/seed` | the GitHub world directly | `run_id`, `run_token` |
| POST | `/_doubleagent/reset` | `{ "run_id": ID }` | `{ "status": "ok" }`; repeatable |

There is no multi-service seed envelope. Reset removes the selected run's files and revokes its token; other runs and the immutable shared stores remain intact. Service restarts discard runs. There is no `/calls` or `/version` endpoint.

## Agent protocols

Agent routes require the raw run token in `X-Doubleagent-Run-Token` (configurable with `--run-token-header` or `DA_RUN_TOKEN_HEADER`). Vendor Authorization never selects a run. Missing, invalid and revoked tokens return 401.

| Protocol | Paths | Operations |
| --- | --- | --- |
| REST | `/api/v3/...` and `/...` | Repository; issues; PRs, diffs, files, comments, replies and reviews; Actions runs, jobs, logs and artifacts; contents, trees, commits and compare; README; releases; search |
| GraphQL | `/api/graphql`, `/graphql`, `/api/v3/graphql` | Schema-valid selections over seeded objects; connections, search, viewer, node, introspection; comments and PR create/update/review/close/reopen/merge |
| Git smart HTTP | `/OWNER/REPO.git/info/refs`, `git-upload-pack`, `git-receive-pack` | Clone, shallow clone, fetch, pull refs and push |

`X-Original-Host: api.github.com` selects the REST/GraphQL surface; `github.com` selects git smart HTTP. Unknown hosts or paths on the wrong surface return 404. Direct local clients can omit this header. It never changes authentication or the advertised origin. `--base-url` supplies the public origin for fake-owned URLs, including `clone_url` and `html_url`.

### REST routes

Every REST endpoint is declared once, in the router module for its area under `github/rest/`, with `@route` or `@repo_route`: method, path template, and handler. `serve` looks a request up in that registry; when several templates match, the one with the most literal characters wins, so `/commits/{ref}/check-runs` beats `/commits/{ref}`. An unknown path, or a known path with a method that is not served, is a gap. Routes marked "Needs git" are served only for repositories whose world has git history. The table below is generated; update it with `python scripts/list_routes.py --write` (a test fails when it is stale).

<!-- routes:start -->
| Method | Path | Needs git | Serves |
| --- | --- | --- | --- |
| GET | `/meta` |  | Instance metadata. |
| GET | `/rate_limit` |  | A fixed rate limit that is never used up. |
| GET | `/repos/{repo}` |  | Repository metadata (open_issues_count is recomputed from the open issues and pull requests). |
| PATCH | `/repos/{repo}` |  | Edit repository settings (description, homepage, features, merge options, default_branch, visibility). |
| GET | `/repos/{repo}/actions/artifacts` |  | All artifacts in the repo. |
| GET | `/repos/{repo}/actions/artifacts/{artifact_id}` |  | One artifact. |
| GET | `/repos/{repo}/actions/artifacts/{artifact_id}/zip` |  | The zip archive of one artifact. |
| GET | `/repos/{repo}/actions/jobs/{job_id}` |  | One job. |
| GET | `/repos/{repo}/actions/jobs/{job_id}/logs` |  | The text log of one job. |
| GET | `/repos/{repo}/actions/runs` |  | List workflow runs (branch, event, status and head_sha filters). |
| GET | `/repos/{repo}/actions/runs/{run_id}` |  | One workflow run (an attempt number selects the same run). |
| GET | `/repos/{repo}/actions/runs/{run_id}/artifacts` |  | Jobs or artifacts of one workflow run. |
| GET | `/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}` |  | One workflow run (an attempt number selects the same run). |
| GET | `/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/artifacts` |  | Jobs or artifacts of one workflow run. |
| GET | `/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs` |  | Jobs or artifacts of one workflow run. |
| GET | `/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/logs` |  | The log archive of one workflow run. |
| GET | `/repos/{repo}/actions/runs/{run_id}/jobs` |  | Jobs or artifacts of one workflow run. |
| GET | `/repos/{repo}/actions/runs/{run_id}/logs` |  | The log archive of one workflow run. |
| GET | `/repos/{repo}/actions/workflows` |  | All workflows in the repo. |
| GET | `/repos/{repo}/actions/workflows/{value}` |  | One workflow by id, path or file name; derived from its runs when the world lists no workflows. |
| GET | `/repos/{repo}/actions/workflows/{value}/runs` |  | Runs of one workflow. |
| GET | `/repos/{repo}/assignees` |  | Users that can be assigned: everyone the world mentions. |
| GET | `/repos/{repo}/branches` | yes | Branches (refs/heads) with their head commit. |
| GET | `/repos/{repo}/branches/{branch}` | yes | One branch with its head commit. |
| POST | `/repos/{repo}/check-runs` | yes | Create a check run for a commit. |
| GET | `/repos/{repo}/check-runs/{check_run_id}` |  | One check run. |
| PATCH | `/repos/{repo}/check-runs/{check_run_id}` | yes | Update a check run's status, conclusion or output. |
| GET | `/repos/{repo}/check-runs/{check_run_id}/annotations` |  | Annotations of one check run (seeded in output.annotations, otherwise none). |
| GET | `/repos/{repo}/collaborators` |  | Users the world mentions, as collaborators (the viewer is admin). |
| GET | `/repos/{repo}/commits` | yes | Commits reachable from sha (default branch), newest first, up to 1000. |
| GET | `/repos/{repo}/commits/{ref}` | yes | A commit with its files (/commits), or the bare git commit object (/git/commits). |
| GET | `/repos/{repo}/commits/{ref}/check-runs` | yes | Check runs, combined status or commit statuses of a commit. |
| GET | `/repos/{repo}/commits/{ref}/pulls` | yes | Pull requests that contain a commit (as head history or merge commit). |
| GET | `/repos/{repo}/commits/{ref}/status` | yes | Check runs, combined status or commit statuses of a commit. |
| GET | `/repos/{repo}/commits/{ref}/statuses` | yes | Check runs, combined status or commit statuses of a commit. |
| GET | `/repos/{repo}/compare/{base}...{head}` | yes | Compare two refs: ahead and behind counts, commits and files from the merge base. |
| GET | `/repos/{repo}/contents` |  | A file or directory: seeded in a sparse world, read from git otherwise. |
| DELETE | `/repos/{repo}/contents/{file_path}` | yes | Delete a file from a branch with one commit. |
| GET | `/repos/{repo}/contents/{file_path}` |  | A file or directory: seeded in a sparse world, read from git otherwise. |
| PUT | `/repos/{repo}/contents/{file_path}` | yes | Create or update a file on a branch with one commit (sha of the current blob is required to update). |
| GET | `/repos/{repo}/contributors` | yes | People with commits, counted from git history and linked to users the world knows. |
| POST | `/repos/{repo}/git/blobs` | yes | Create a blob from utf-8 or base64 content. |
| GET | `/repos/{repo}/git/blobs/{sha}` | yes | A git blob, base64 encoded. |
| POST | `/repos/{repo}/git/commits` | yes | Create a commit object from a tree and parents (no ref moves). |
| GET | `/repos/{repo}/git/commits/{ref}` | yes | A commit with its files (/commits), or the bare git commit object (/git/commits). |
| GET | `/repos/{repo}/git/matching-refs/{ref}` | yes | Git references whose name starts with the prefix. |
| GET | `/repos/{repo}/git/ref/{ref}` | yes | One git reference such as heads/main or tags/v1; /git/refs/<prefix> lists the references under a prefix, as GitHub does. |
| POST | `/repos/{repo}/git/refs` | yes | Create a branch or tag pointing at an existing commit. |
| DELETE | `/repos/{repo}/git/refs/{ref}` | yes | Delete a branch or tag (not the default branch, not pull request refs). |
| GET | `/repos/{repo}/git/refs/{ref}` | yes | One git reference such as heads/main or tags/v1; /git/refs/<prefix> lists the references under a prefix, as GitHub does. |
| PATCH | `/repos/{repo}/git/refs/{ref}` | yes | Move a branch or tag to another commit; without force only a fast-forward is allowed. |
| POST | `/repos/{repo}/git/tags` | yes | Create an annotated tag object (the tag ref is created separately with POST /git/refs). |
| GET | `/repos/{repo}/git/tags/{sha}` | yes | An annotated tag object (tagger, message and the object it points at). |
| POST | `/repos/{repo}/git/trees` | yes | Create a tree from blob entries (path, mode, sha or content) on top of an optional base_tree. |
| GET | `/repos/{repo}/git/trees/{ref}` | yes | A git tree (recursive when asked). |
| GET | `/repos/{repo}/issues` |  | List issues and pull requests, as GitHub does (state filter, pagination). |
| POST | `/repos/{repo}/issues` |  | Create an issue (title, body, labels; assignees are recorded by login). |
| GET | `/repos/{repo}/issues/comments` |  | All issue comments (/issues/comments) or review comments (/pulls/comments) in the repo. |
| DELETE | `/repos/{repo}/issues/comments/{comment_id}` |  | Delete an issue comment or a review comment. |
| GET | `/repos/{repo}/issues/comments/{comment_id}` |  | One issue comment (/issues/comments) or review comment (/pulls/comments). |
| PATCH | `/repos/{repo}/issues/comments/{comment_id}` |  | Edit the body of an issue comment or a review comment. |
| GET | `/repos/{repo}/issues/{number}` |  | An issue (or a pull request, by its number). |
| PATCH | `/repos/{repo}/issues/{number}` |  | Update an issue's title, body, state or state reason. |
| DELETE | `/repos/{repo}/issues/{number}/assignees` |  | Add or remove assignees (logins) on an issue or pull request. |
| POST | `/repos/{repo}/issues/{number}/assignees` |  | Add or remove assignees (logins) on an issue or pull request. |
| GET | `/repos/{repo}/issues/{number}/comments` |  | Comments on an issue or pull request conversation. |
| POST | `/repos/{repo}/issues/{number}/comments` |  | Comment on an issue or pull request conversation. |
| GET | `/repos/{repo}/issues/{number}/labels` |  | Labels on an issue or pull request. |
| POST | `/repos/{repo}/issues/{number}/labels` |  | Add labels to an issue or pull request; unknown labels are created. |
| PUT | `/repos/{repo}/issues/{number}/labels` |  | Replace all labels of an issue or pull request. |
| DELETE | `/repos/{repo}/issues/{number}/labels/{name}` |  | Remove one label from an issue or pull request. |
| DELETE | `/repos/{repo}/issues/{number}/lock` |  | Lock or unlock the conversation of an issue or pull request. |
| PUT | `/repos/{repo}/issues/{number}/lock` |  | Lock or unlock the conversation of an issue or pull request. |
| GET | `/repos/{repo}/issues/{number}/timeline` |  | Timeline of an issue or pull request, built from its comments, reviews and review comments. |
| GET | `/repos/{repo}/labels` |  | Labels the repository defines. |
| POST | `/repos/{repo}/labels` |  | Create a repository label (name, color, description). |
| DELETE | `/repos/{repo}/labels/{name}` |  | Delete a label and remove it from every issue and pull request. |
| GET | `/repos/{repo}/labels/{name}` |  | One repository label by name. |
| PATCH | `/repos/{repo}/labels/{name}` |  | Rename a label or change its color or description, everywhere it is used. |
| GET | `/repos/{repo}/milestones` |  | Milestones (state open by default, or closed or all). |
| POST | `/repos/{repo}/milestones` |  | Create a milestone (title, state, description, due_on). |
| DELETE | `/repos/{repo}/milestones/{number}` |  | Delete a milestone; issues that carried it lose it. |
| GET | `/repos/{repo}/milestones/{number}` |  | One milestone with its open and closed issue counts. |
| PATCH | `/repos/{repo}/milestones/{number}` |  | Change a milestone's title, description, due date or state. |
| GET | `/repos/{repo}/pulls` |  | List pull requests (state, base and head filters, pagination). |
| POST | `/repos/{repo}/pulls` |  | Create a pull request, and its pull ref when the repo has git history. |
| GET | `/repos/{repo}/pulls/comments` |  | All issue comments (/issues/comments) or review comments (/pulls/comments) in the repo. |
| DELETE | `/repos/{repo}/pulls/comments/{comment_id}` |  | Delete an issue comment or a review comment. |
| GET | `/repos/{repo}/pulls/comments/{comment_id}` |  | One issue comment (/issues/comments) or review comment (/pulls/comments). |
| PATCH | `/repos/{repo}/pulls/comments/{comment_id}` |  | Edit the body of an issue comment or a review comment. |
| GET | `/repos/{repo}/pulls/{number}` |  | A pull request, or its diff or patch when the Accept header asks for one. |
| PATCH | `/repos/{repo}/pulls/{number}` |  | Update a pull request's title, body, state, base or maintainer setting. |
| GET | `/repos/{repo}/pulls/{number}/comments` |  | Review comments on a pull request. |
| POST | `/repos/{repo}/pulls/{number}/comments` |  | Create a review comment on a pull request, or a reply when in_reply_to is given. |
| POST | `/repos/{repo}/pulls/{number}/comments/{comment_id}/replies` |  | Reply to a review comment. |
| GET | `/repos/{repo}/pulls/{number}/commits` | yes | Commits a pull request adds. |
| GET | `/repos/{repo}/pulls/{number}/files` |  | Files a pull request changes, from the merge base. |
| GET | `/repos/{repo}/pulls/{number}/merge` |  | 204 when the pull request is merged, 404 when not. |
| PUT | `/repos/{repo}/pulls/{number}/merge` |  | Merge a pull request (merge, squash or rebase); conflicts return 405. |
| DELETE | `/repos/{repo}/pulls/{number}/requested_reviewers` |  | Request or withdraw review from users (logins). |
| GET | `/repos/{repo}/pulls/{number}/requested_reviewers` |  | People whose review is requested (teams are not modelled). |
| POST | `/repos/{repo}/pulls/{number}/requested_reviewers` |  | Request or withdraw review from users (logins). |
| GET | `/repos/{repo}/pulls/{number}/reviews` |  | Reviews on a pull request. |
| POST | `/repos/{repo}/pulls/{number}/reviews` |  | Submit a review (APPROVE, REQUEST_CHANGES, COMMENT or PENDING). |
| DELETE | `/repos/{repo}/pulls/{number}/reviews/{review_id}` |  | Delete a pending review and its comments. |
| GET | `/repos/{repo}/pulls/{number}/reviews/{review_id}` |  | One review. |
| GET | `/repos/{repo}/pulls/{number}/reviews/{review_id}/comments` |  | Review comments that belong to one review. |
| PUT | `/repos/{repo}/pulls/{number}/reviews/{review_id}/dismissals` |  | Dismiss an approving or change-requesting review with a message. |
| POST | `/repos/{repo}/pulls/{number}/reviews/{review_id}/events` |  | Submit a pending review (APPROVE, REQUEST_CHANGES or COMMENT). |
| PUT | `/repos/{repo}/pulls/{number}/update-branch` | yes | Merge the base branch into the pull request's head branch (202); 422 when there is nothing to merge. |
| GET | `/repos/{repo}/readme` |  | The repository README. |
| GET | `/repos/{repo}/releases` |  | List releases. |
| POST | `/repos/{repo}/releases` |  | Create a release; its tag is created at target_commitish (default branch) when it does not exist. |
| GET | `/repos/{repo}/releases/{key}` |  | One release: latest, tags/<tag> or an id. |
| DELETE | `/repos/{repo}/releases/{release_id}` |  | Delete a release (its tag stays). |
| PATCH | `/repos/{repo}/releases/{release_id}` |  | Edit a release (name, body, draft, prerelease, tag_name, target_commitish). |
| POST | `/repos/{repo}/statuses/{sha}` | yes | Create a commit status (error, failure, pending or success) for a commit. |
| GET | `/repos/{repo}/tags` | yes | Tags (refs/tags) with their commit. |
| GET | `/repos/{repo}/tarball/{ref}` | yes | A source archive of a branch, tag or commit. |
| GET | `/repos/{repo}/topics` |  | Repository topics, as seeded in the repository metadata. |
| PUT | `/repos/{repo}/topics` |  | Replace the repository topics (lowercase, at most 20). |
| GET | `/repos/{repo}/zipball/{ref}` | yes | A source archive of a branch, tag or commit. |
| GET | `/search/issues` |  | Search issues and pull requests (repo:, is:, state: and words). |
| GET | `/user` |  | The authenticated user (the world's viewer). |
| GET | `/users/{login}` |  | A user the world mentions (the viewer, repository owners, authors, assignees). |
<!-- routes:end -->

PR files, PR file totals, and compare files start at the merge base, matching the PR diff. Commit file lists compare parent to commit. Git-backed contents, PR files, diffs, and file totals come from the private repository; sparse worlds without git retain their seeded projections. Download URLs serve file bytes through `raw=1`, including rewritten raw-GitHub URLs. Branch pushes update the corresponding pull ref and API head together. REST and GraphQL share PR mutation validation and timestamps.

PR creation creates its pull ref. Merging builds real commits in the private repository: `merge` makes a two-parent merge commit, `squash` one commit with the pull request's tree, `rebase` replays each commit onto the base keeping authors (the run's viewer commits). A conflict, or a head the base already contains, returns `405` and changes nothing. Merging into the default branch closes issues named by "fixes/closes/resolves #N" in the pull request body. This service models the requested agent operations, rather than every GitHub feature. Unsupported mutation fields return an explicit error. Display fields omitted from a sparse world receive schema-valid defaults; missing domain objects receive a not-found response and a gap record.

The full public GitHub schema is pinned and attributed in [SCHEMA_LICENSE.md](../github/SCHEMA_LICENSE.md). The resolver tolerates the overlapping `User.name`/`Team.name` selections accepted by GitHub and generated by `gh`.

## World data

`github/fixtures/widgets.json` is the hand-authored synthetic template. `python -m doubleagent.github.fixtures DIRECTORY` builds deterministic git history and resolves the template into `DIRECTORY/world.json`. No git binaries or real Islo data are committed.

```json
{
  "version": 1,
  "id": "example-world",
  "now": "2026-01-02T03:04:05Z",
  "viewer": {"login": "eval-bot", "id": 99, "node_id": "U_99"},
  "repos": {
    "acme/widgets": {
      "repository": {"name": "widgets", "full_name": "acme/widgets", "default_branch": "main"},
      "issues": {}, "pulls": {}, "comments": [], "reviews": [],
      "review_comments": [], "check_runs": [], "workflow_runs": [],
      "jobs": [], "artifacts": [], "releases": [], "contents": {}, "files": {}
    }
  }
}
```

Collections contain REST-shaped objects. Issues and pulls are keyed by their number as a string; comments use `issue_number`, reviews and review comments use `pull_number`, and jobs and artifacts use `run_id`. A workflow or job's `log` and an artifact's `archive` hold inline text or `{ "$blob": "SHA256_HEX" }`. Hash payloads are read lazily from `--object-root/SHA256_HEX` and verified before serving. Missing payloads are gaps. Service storage paths never come from HTTP requests.

A repository's optional `git` field names a shared store and the selected history:

```json
{
  "store": "acme/widgets",
  "commits": ["FULL_40_CHARACTER_COMMIT_SHA"],
  "refs": {"refs/heads/main": "FULL_40_CHARACTER_COMMIT_SHA"}
}
```

The shared bare repo is `--git-root/acme/widgets.git`. Materialization packs the selected commits and their ancestor closure into a new private repo. It uses no shared alternates or hardlinks, so later objects in the store are unavailable to the run. Ref targets must be selected commits. Each `refs/pull/N/head` must match the corresponding PR head. SHA-bearing GitHub objects must exist in the selected history.

## Failure behavior and runtime

Unsupported requests and missing world objects return errors. Rejected requests restore JSON state and git refs, including earlier fields in a GraphQL mutation, partially accepted multi-ref pushes and receive-pack backend failures. ID allocation remains monotonic within each run. REST lists support page/per_page and basic state filters; GraphQL connections support first/last/after/before. The SDK limits request bodies to 32 MiB; git subprocesses and connections have 60-second timeouts.

The deployed entry point has no HTTP call log. Gateway spans provide request evidence. `scripts/testing.py` contains a test-only observer and TLS gateway stand-in so the moved real-client assertions can run unchanged. Neither is used by `server/main.py`.

The container includes Git 2.47 and runs the service as an unprivileged user. The proof uses a read-only root filesystem, immutable fixture stores and temporary writable run files. Deployment network policy and TLS termination remain gateway/operator responsibilities. See [running and verification](../README.md).

## Public contracts

`tests/contracts/github-rest.json` stores projected key/type contracts recorded with GET-only requests to the public `cli/cli` repo. Regenerate them with `scripts/record_contract.py` and its required public object identifiers. `tests/test_contract.py` applies those contracts to the fake. GraphQL's key skeleton is grounded read-only against public `octocat/Hello-World` PR 4558. Public recording requires the host's authenticated `gh`; the service never receives that credential. Recordings include shapes, not repository content.


## Gateway original-host transport

After SDK run authentication, exact GitHub API/git and raw host surfaces may be
selected by `X-Original-Host`. Routed URLs retain canonical GitHub origins.
Raw `GET`/`HEAD /{owner}/{repo}/{ref}/{path}` on `raw.githubusercontent.com`
reads the same synthetic contents as REST, with no external fetch. Encode a
slash-containing ref as one segment; missing files/directories and unsupported
verbs are gaps. Release uploads remain unsupported. Local clients retain
`--base-url` URLs and both REST prefixes. See the combined dispatcher's HTTP tests
and deployment guide for the five-host gateway contract.
