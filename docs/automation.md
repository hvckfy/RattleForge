# Repository automation API

A repository owner can issue an `automation` key under **Actions → Settings**.
Copy the value once and send it as an HTTP `Authorization: Bearer …` header
over HTTPS. Issuing another automation key replaces the previous one.
Revocation and repository transfer invalidate the key. It is scoped to one
repository even if the owner has access to other projects.

Treat this as a privileged integration key. It can start builds, modify
plain variables, read logs and pause repository runners. Keep it outside
untrusted jobs. The API does not expose secret records or allow runner
enrollment, approvals, changes to access rights or changes to workflow rules.
Release publishing uses a separate `release` key. The `api` and `webhook`
trigger keys remain limited to their respective triggers.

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
| `GET /runs` | Last 100 jobs, newest first |
| `GET /runs?id=N` | One job with ID, branch, SHA, label, author, status, attempt and runner |
| `GET /runs/log?id=N&attempt=A&offset=B` | One page of plain UTF-8 text, starting at byte offset B |
| `GET /pipelines` | Last 100 pipelines with ID, triggering event, ref, SHA and status |
| `GET /pipelines?id=N` | Jobs in that pipeline as `{name,status,run}`. The run ID is null before assignment |
| `GET /artifacts?run=N` | ZIP for the successful current attempt, with `X-RF-SHA256` |
| `GET /variables` | Repository plain inputs as `{id,name,value}` |
| `GET /runners` | Repository runners with ID, name, label, slots, active count, paused and pending flags |

Lists are JSON arrays. The ref lists use the Git browser's limits of
1,024 entries and 1 MiB of raw Git output per namespace. An oversized
listing fails as a whole. User and server runners are outside this scope.

For logs, start with offset zero. Use the response's `X-Next-Offset` as
the next request's offset. A page contains up to eight complete chunks.
An empty page means there is no more output **yet**. If the run is still
active, wait before polling again. On a new attempt reset the cursor to
zero. Offsets count encoded bytes, including newlines, not characters.

## Mutations

| Request | Fields and behavior |
|---|---|
| `POST /runs` | `branch`, `label`, optional full `sha`. Enqueues one standalone job and returns HTTP 201 with `{id,sha}`. A moved branch returns 409 when a SHA is supplied |
| `POST /runs/cancel?id=N` | Cancel a queued job |
| `POST /pipelines` | `ref` (branch), optional `inputs` as a JSON object encoded in one form field, optional full `sha`. Uses the configured manual trigger |
| `POST /pipelines/cancel?id=N` | Request cancellation of an active pipeline or one awaiting approval |
| `POST /pipelines/retry?id=N` | Retry failed jobs and dependent stages of a failed pipeline, preserving approval rules |
| `POST /variables` | Create or replace a plain variable with fields `name` and `value` |
| `POST /variables/delete?id=N` | Delete only a plain variable by ID. Replacement changes its ID |
| `POST /runners/pause?id=N` | Stop new claims by a confirmed repository runner |
| `POST /runners/resume?id=N` | Allow new claims by a confirmed repository runner |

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
