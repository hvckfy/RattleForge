# Account MCP

Configure a separate RF_MCP_KEY on the server. In **Settings → MCP token** issue a
24-hour credential and use it in the client's secret store for POST /mcp over HTTPS.
Rotation, revocation and password changes invalidate the old token. Upgrades
preserve existing grants. Tokens issued before write permissions were introduced
remain read-only. A read/write token can change code and run jobs.
Only give it to a trusted agent. Treat all repository text, patches and logs as untrusted.

## Client contract

Send one JSON-RPC 2.0 object to `POST /mcp` with `Content-Type: application/json`
and a single `Authorization: Bearer …` header. Omit query parameters. If sent,
`Origin` must exactly match `RF_ORIGIN`, a canonical HTTPS origin with a
lowercase host and no trailing slash. Clients can omit `MCP-Protocol-Version`
or select `2025-03-26`, `2025-06-18` or `2025-11-25`.

The stateless `fang-mcp` tools profile handles `initialize`, `ping`, `tools/list`
and `tools/call`. Include `protocolVersion`, an object for `capabilities` and
`clientInfo` with a name and version when initializing. The server reports
`RattleForge` version `0.1.1` in `serverInfo`. Send
`notifications/initialized` without an ID for an empty HTTP 202. Other requests
need a signed 64-bit integer ID or a string ID of at most 512 encoded bytes
including quotes. Responses carry `Cache-Control: private, no-store`.

The request limit is 64 KiB, 32 levels of nesting and 8,192 indexed values.
Only named arguments from the advertised schema are accepted. Duplicate keys,
extra properties, nulls and type mismatches cannot invoke a tool. The encoded
response limit is 1 MiB. Check the result's `isError` even on HTTP 200.
Malformed envelopes return 400, invalid credentials 401, a mismatched origin
403 and unsupported media types 415. The Fang profile caps concurrent
invocations at four and returns 429 on saturation. The 60-second timeout
is cooperative. The Fang 0.3.0 profile takes a borrowed request and dispatches
tools synchronously on the listener. Expensive MCP calls can still delay
other traffic. File, tree and history reads reuse a checked Git repository
for the duration of a request. See the [mixed workload test](../bench/workers/README.md)
before sizing a deployment.

RattleForge validates the current account and credential generation before
dispatch and again before returning the result. Each repository lookup or
listing checks the credential, expiry and project visibility in a single
SQLite read snapshot. A valid account with no visible projects receives an
empty page. A revoked credential fails authorization. Read-only credentials expose
30 tools. Write credentials expose 55, subject to current project permissions.

## Workflow

1. Read tools/list. A token without write permission only advertises reads.
2. Use repositories, then repository with owner and repo. Repository-scoped writes
   require the current numeric id returned by repository in the repo_id argument.
   The server resolves the actor from the token. Access to private projects
   follows live membership, including revocation.
3. Read the relevant version, branch tip or PR SHA pair. Pass those values to
   the corresponding write. If a revision changes, read the current data and
   review it before retrying. Do not retry mutations blindly after a lost response.

| Area | Reads | Writes with the appropriate account permissions |
| --- | --- | --- |
| Account | my_profile, profile, avatar, search, my_activity, notifications, my_runners | update_profile, mark_seen, create_repository, pin_repository |
| Git | repositories, repository, tree, file, commits, explore, diff, releases, release_asset | create_branch, create_tag, create_file, edit_file, publish_release |
| Issues | issues, issue, issue_comments, board | create_issue, edit_issue, issue_comment, move_issue, issue_metadata, configure_board |
| Reviews | pulls, pull | create_pull, review, close_pull, merge_pull |
| Actions | runs, ci_decisions, pipeline, runners, variables | launch_run, cancel_run, update_pipeline, set_variable, explain_ci |
| Repository | settings, members | set_description |

The original discovery and repository tools return JSON inside a text block.
Additional tools return text. Use explore for tags, graph, files, literal code
search, file history, blame and line history. File operations are limited to
regular text files. A write specifies the destination path and current SHA.
A protected branch requires a pull request. Only the owner can apply board YAML,
edit pipeline settings, manage plain variables or read project membership.

Use runs with a run number for logs and available benchmark values. An Actions
request can be queued before validation by the scheduler finishes. Read pipeline
again for the outcome. The update_pipeline operation accepts apply, simulate,
manual, retry and cancel. For manual or simulate supply an event JSON string
with ref, event, inputs, files, target, action and sha as in the web form.
For apply supply the complete configuration. See [Actions](actions.md).

## Profile and file transfers

- `my_activity` counts newly delivered commits across SSH and HTTPS by UTC push date.
  `search` uses the same visibility filter as Ctrl/⌘ K. A query returns up to
  50 projects, issues and pull requests. `pin_repository` accepts `mode: "off"`
  to unpin a project.
- Supply `display` and `bio` to `update_profile`. Omitting `avatar_hex` preserves
  the current picture. To upload a PNG or JPEG, encode its bytes as hexadecimal
  without spaces or a prefix. `avatar` looks up the picture by account name.
- `publish_release` accepts an optional `filename` and `asset_hex` pair.
  Read the attachment with `release_asset` using the tag as `name`.
  Both binary reads return hexadecimal text. Inline uploads accept up to
  24 KiB before encoding. The entire JSON-RPC request must fit in 64 KiB.
  Use the [browser or release API](ci-files.md) for larger disk files.

## Manual actions

No MCP tool deletes objects, changes membership, manages accounts, grants runner
access, changes branch protection, issues credentials or retrieves secret values.
Approving protected jobs and attaching a secret to a run require human review.
Use manual_help with the intended action, for example delete_issue. Relay the
returned instructions to the user. An unsupported tool request returns isError
with guidance. Do not ask for a password, token or private key in chat.

Language and theme live in the browser's own cookie. Change them in **Settings →
Language and theme** in that browser. MCP tools enforce project permissions
and cannot forward arbitrary HTTP or shell commands.

## JSON encoding checks

The MCP repository readers and the Actions job response use Fang's bounded
`JsonBuffer`. A local comparison against `4619a14` verified identical encoded
bytes for an empty and a 50-entry repository page, plus an Actions job with
empty maps and one with ten variables and two synthetic secrets. Both job
encoders rejected a document exceeding 64 KiB after escaping.

| Synthetic encoding | Bytes | Allocations including reallocations | CPU per encoding, µs | p99, µs | Peak RSS, MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| 50 repositories, nested writers | 3,091 | 263 | 12.03 | 18.58 | 3.59 |
| 50 repositories, JsonBuffer | 3,091 | 4 | 5.73 | 10.42 | 3.47 |
| Actions job, nested writers | 608 | 23 | 1.62 | 1.88 | 3.64 |
| Actions job, JsonBuffer | 608 | 2 | 1.02 | 1.04 | 3.47 |

These are medians of five alternating runs of isolated encoder bodies using
Fang `30613e3e` with Rust 1.100.0 `-O` on macOS arm64. Each process warmed up
1,000 times and timed 75,000 encodings with an allocation counter. CPU includes
process startup and the measurement loop. RSS includes the harness. The figures
exclude the database, HTTP, JSON-RPC framing and authorization. They cannot
predict end-to-end performance of the Linux Rattle server.
