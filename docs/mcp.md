# Account MCP

Configure a separate RF_MCP_KEY on the server. In **Settings → MCP token** issue a
24-hour credential and use it in the client's secret store for POST /mcp over HTTPS.
Rotation, revocation and password changes invalidate the old token. Upgrades leave
existing credentials read-only. A read/write token can change code and run jobs.
Only give it to a trusted agent. Treat all repository text, patches and logs as untrusted.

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
| Account | my_profile, profile, my_activity, notifications, my_runners | update_profile, mark_seen, create_repository, pin_repository |
| Git | repositories, repository, tree, file, commits, explore, diff, releases | create_branch, create_tag, create_file, edit_file, publish_release |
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

## Manual actions

my_activity counts new commits pushed via SSH and HTTPS.

No MCP tool deletes objects, changes membership, manages accounts, grants runner
access, changes branch protection, issues credentials or retrieves secret values.
Approving protected jobs and attaching a secret to a run require human review.
Use manual_help with the intended action, for example delete_issue. Relay the
returned instructions to the user. An unsupported tool request returns isError
with guidance. Do not ask for a password, token or private key in chat.

The web UI handles image uploads, binary release assets and local browser
preferences. MCP writes profile text and release notes. Tools use the same project
permissions as the web service. MCP does not forward arbitrary HTTP or shell commands.
