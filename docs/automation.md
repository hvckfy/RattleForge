# Repository automation API

A repository owner can issue an `automation` key under **Settings → Actions**.
Copy the value once and send it as an HTTP `Authorization: Bearer …` header
over HTTPS. Issuing another automation key replaces the previous one.
Revocation and repository transfer invalidate the key. It is scoped to one
repository even if the owner has access to other projects.

Treat this as a privileged integration key. It can start builds, modify
plain variables, read logs and pause repository runners. Keep it outside
untrusted jobs. The API does not expose secret records or allow runner
enrollment, approvals, changes to access rights or changes to workflow rules.
The owner can issue a separate `refs` key to create and delete branches
and tags. Release publishing uses a `release` key or an approved job
credential. The `api` and `webhook` keys remain limited to their respective
triggers. Keep each key in a separate header file. Rotation replaces only
the selected scope.

## Calling the API

Paths below are relative to `/api/v1`. POST fields use
`application/x-www-form-urlencoded`. Pass query parameters in the URL as
shown. JSON documents are UTF-8. Successful responses carry `Cache-Control:
no-store`. Use a header file readable only by the integration account with
a single `Authorization: Bearer …` line. The following example pins the
standalone job to the expected tip of `main`.

```sh
base=https://forge.example/api/v1
curl --fail --header @./automation.header "$base/repository"
curl --fail --header @./automation.header "$base/branches"
curl --fail --header @./automation.header "$base/runs" \
  --data-urlencode branch=main --data-urlencode label=linux \
  --data-urlencode "sha=$(git rev-parse HEAD)"
```

| Request | Result |
|---|---|
| `GET /repository` | Project ID, owner, name, private flag and default branch |
| `GET /branches` | Branches as `{name,sha}` |
| `GET /tags` | Tags as `{name,sha}`. Annotated tags return the tag object's own ID |
| `GET /branches?name=main` | Exact branch tip as `{name,sha}` |
| `GET /tags?name=v1` | Exact tag as `{name,sha,commit}`. Use `sha` for deletion and `commit` for releases. A tag on a tree or blob has a null commit |
| `GET /runs` | Last 100 jobs, newest first |
| `GET /runs?id=N` | One job with ID, branch, SHA, label, author, status, attempt and runner |
| `GET /runs/log?id=N&attempt=A&offset=B` | One page of plain UTF-8 text, starting at byte offset B |
| `GET /pipelines` | Last 100 pipelines with ID, triggering event, ref, SHA and status |
| `GET /pipelines?id=N` | Jobs in that pipeline as `{name,status,run}`. The run ID is null before assignment |
| `GET /artifacts?run=N` | ZIP for the successful current attempt, with `X-RF-SHA256` |
| `GET /variables` | Repository plain inputs as `{id,name,value}` |
| `GET /variables?id=N` | One plain input. Secrets and scoped inputs return 404 |
| `GET /runners` | Repository runners with ID, name, label, slots, active count, paused and pending flags |
| `GET /runners?id=N` | One runner. User and server runners are outside this scope |

Lists are JSON arrays. Use `?limit=25` for the first page of runs, pipelines,
runners or releases. Append `&before=N` using the last ID returned to fetch
the next page. Results are ordered by descending ID. The default and
maximum page sizes are 100, or 50 for releases. Stop on an empty page.
Runner lookups and pages select only the requested rows within the repository.
Reading a run's status skips its log preview. Fetch output with `GET /runs/log`.

Branches and tags are ordered by ref name. Use `?offset=0&limit=25`, then
increase the offset by the page length. Concurrent changes may shift these
offsets. The ref lists use the Git browser's limits of 1,024 entries and
1 MiB of raw Git output per namespace. An oversized listing fails as a whole. A lookup by name works independently of those
limits. URL-encode ref names in query parameters.

For logs, start with offset zero. Use the response's `X-Next-Offset` as
the next request's offset. A page contains up to eight complete chunks.
An empty page means there is no more output **yet**. If the run is still
active, wait before polling again. On a new attempt reset the cursor to
zero. Offsets count UTF-8 bytes, including newlines. The browser has a
separate session-authenticated [live feed](web-interface.md#live-updates).

## Mutations

| Request | Fields and behavior |
|---|---|
| `POST /runs` | `branch`, `label`, optional full `sha`. Enqueues one standalone job and returns HTTP 201 with `{id,sha}`. A moved branch returns 409 when a SHA is supplied |
| `POST /runs/cancel?id=N` | Cancel a queued or running job. An active lease becomes invalid immediately. The worker stops on its next lease check |
| `POST /runs/retry?id=N` | Repeat a failed or cancelled standalone job. Returns HTTP 201 and a fresh `{id,sha}` for the original branch, SHA and label |
| `POST /pipelines` | `ref` (branch), optional `inputs` as a JSON object encoded in one form field, optional full `sha`. Uses the configured manual trigger |
| `POST /pipelines/cancel?id=N` | Request cancellation of an active pipeline or one awaiting approval |
| `POST /pipelines/retry?id=N` | Retry failed jobs and dependent stages of a failed pipeline, preserving approval rules |
| `POST /variables` | Create or replace a plain variable with fields `name` and `value` |
| `POST /variables/delete?id=N` | Delete only a plain variable by ID. Replacement changes its ID |
| `POST /runners/pause?id=N` | Stop new claims by a confirmed repository runner |
| `POST /runners/resume?id=N` | Allow new claims by a confirmed repository runner |
| `POST /runners/slots?id=N` | Set `slots` from 1 to the registration limit. Pause the runner first and let active jobs drain |

Standalone retries require an unchanged branch tip and a record that the
original run was explicitly queued as a standalone job. Old runs without
this record, protected jobs and pipeline jobs return 409. Use the pipeline
retry endpoint for workflow jobs. Its scheduler rechecks the approval rules.

Pipeline mutations return HTTP 202 and `{"queued":true}` once persisted.
The scheduler must be running. It evaluates rules, inputs and revisions
later, so acceptance alone does not mean a job will run. A manual pipeline
can request an older SHA reachable from the selected branch, subject to
the scheduler's historical-run policy. Retry and cancellation require the
current workflow revision. The queue allows up to 32 pending requests per
project. Pipeline IDs and job run IDs are distinct. A retried job receives
a new run ID. Other successful mutations without a response body return 204.

Variable names match `[A-Z][A-Z0-9_]{0,47}`. Values are 1–1,024 bytes with
no ASCII control characters. Up to 16 plain inputs are available per
repository. A variable cannot overwrite a secret.

Malformed requests return 400, invalid credentials or a wrong key scope
return 403, missing resources return 404, state conflicts return 409 and
invalid values return 422. Avoid blindly resubmitting a timed-out launch.
Check the run or pipeline list first.


## Create and delete refs

Use a dedicated `refs` key. It also permits `GET /branches` and `GET /tags`.
A ref change can trigger workflows, so grant this key only to trusted writers.
The `automation` key retains read access to these two lists.

| Request | Required fields |
|---|---|
| `POST /branches` | `name`, source `branch`, full source tip `sha` |
| `POST /tags` | `name`, source `branch`, full source tip `sha`. Creates a lightweight tag |
| `POST /branches/delete` | `name` and full current branch `sha` |
| `POST /tags/delete` | `name` and full current tag object `sha` from `GET /tags` |

Supply names without a `refs/heads/` or `refs/tags/` prefix. Git verifies
the expected object ID in the same transaction that changes the ref.
Success returns 204. A stale ID, duplicate creation or disallowed change
returns 409. The API preserves default, protected and last branches, branches
used by open pull requests and tags associated with releases, including drafts.
For an annotated tag use its tag object ID for deletion and its peeled
commit ID for a release.

```sh
curl --fail --header @./refs.header "$base/branches" \
  --data-urlencode name=build/staging --data-urlencode branch=main \
  --data-urlencode "sha=$(git rev-parse HEAD)"
```

## Publish from a tag job

An approved, project-scoped [Docker runner](../runner/NATIVE.md#publishing-from-a-tag)
can issue a short-lived `release` grant for a job with `api_scope: release`.
Use `RF_API_URL` as the base URL and send `RF_JOB_TOKEN` as a Bearer token
for the [release endpoints](ci-files.md). Avoid writing it to a log or artifact.

The grant is limited to the triggering `RF_TAG` and `RF_COMMIT`. Omit `branch`
entirely when creating the release. A job may upload files or attach an
artifact from an explicitly approved dependency with the same commit.
Artifact imports require `import_artifacts: true` and runner opt-in.
The release index and file downloads are limited to that release. Publishing
it as latest clears the previous latest flag. Reissuing the token,
cancellation, finish and lease loss end the grant.

## Generated response models

The [OpenAPI 3.2 schema](../api/automation.json) defines two response models.
`BranchTip` covers an exact branch lookup (HTTP 200). `RunCreated` covers
standalone run creation and retry (HTTP 201). The server still handles
routing, permissions and form parsing. The schema deliberately leaves
`paths` empty. List responses use Fang's `JsonBuffer::write_array` to encode
each row directly into a single buffer capped at 4 MiB. Tags that point to
objects other than commits still have a nullable commit field.

The [checked-in codecs](../api/automation.rt) use the generator pinned with
[Fang 0.3.0 (eb3c0179)](https://github.com/hvckfy/Rattle-Fang/tree/eb3c017963684453df0273cc1ec884357ebb72ba/tools/fang-openapi-codegen).
After editing the schema or changing `FANG_REV`, regenerate from the repository
root on the Linux build host. Review the diff before committing both files.

```sh
set -eu
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
bazel run @fang//tools/fang-openapi-codegen:fang_openapi_codegen -- --json-codecs \
  < api/automation.json > "$tmp"
install -m 644 "$tmp" api/automation.rt
```

The release workflow compares the native generator's output byte for byte
with the checked-in source. The HTTP smoke suite checks exact response
bytes, including member order, escaping, content type and status codes.
