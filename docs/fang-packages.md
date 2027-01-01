# Fang in RattleForge 0.1.1

[MODULE.bazel](../MODULE.bazel) selects [Fang 0.3.0 at eb3c0179](https://github.com/hvckfy/Rattle-Fang/tree/eb3c017963684453df0273cc1ec884357ebb72ba).
All Fang modules and the automation model generator use this source revision.
Individual package versions have their own numbering. The process dependency
matches the commit in Fang’s submodule.

| Path | Shared implementation | RattleForge policy |
|---|---|---|
| HTTP, TLS and events | Fang readiness router, SSE, typed request values, JSON buffers, `fang_https_openssl` | Browser and API routes, authorization, event cursors and reconnects |
| [Git](../forge_git/README.md) | `rattle_git` readers, guarded ref writes, patches and merge strategies | Repository visibility, branch rules, source ref selection and review records |
| [Smart HTTP](git-transport.md) | `fang_git_http`, `fang_auth`, `fang_process_stream`, `rattle_process` | Keyed credential lookup, revocation checks, push markers and archive selection |
| [Files](ci-files.md) | `fang_files`, `fang_files_ready`, `fang_files_linux`, `fang_sha256` | Quotas, expiring reservations, resumable offsets, attachment metadata and retention |
| [Concurrency](../bench/workers/README.md) | `fang_workers`, `fang_resilience` permits | Queue sizes, overload responses and independent pools for each workload |
| [Actions](actions.md) | `fang_jobs`, `fang_jobs_sqlite`, `fang_secrets`, `fang_aes_gcm` | Eligibility, trust, masking, attempts, retries and the scheduler |
| Accounts | `fang_password`, `fang_api_auth`, `fang_sqlite` typed rows and transactions | Membership, browser sessions, access grants, scope and revocation |
| [MCP](mcp.md) and [automation](automation.md) | `fang_mcp`, Fang JSON and OpenAPI codecs | Tool catalog, account permissions, pagination and response models |
| Startup | `fang_config` typed environment input and `fang_log` | Transfer ceilings, defaults and redacted startup diagnostics |

## Local code retained by design

- The [Linux adapter](https://github.com/hvckfy/Rattle-Fang/tree/eb3c017963684453df0273cc1ec884357ebb72ba/packages/fang-files/linux)
  in [#807](https://github.com/hvckfy/Rattle-Fang/issues/807) pins a directory
  and publishes anonymous drafts. Its C shim, Linux kernel, filesystem and
  procfs remain trusted. SQLite and the filesystem have separate commit
  points. Keep the [upgrade and recovery procedure](../deploy/server/README.md#blob-storage-on-linux).
  Static assets are embedded. No upload directory is served as a public tree.
- The [optional TLS HTTP/2 target](https://github.com/hvckfy/Rattle-Fang/tree/eb3c017963684453df0273cc1ec884357ebb72ba/packages/fang-https-openssl)
  requires h2 and buffers up to 64 KiB per stream direction. Git, large
  files and live event routes use the streaming HTTP/1 listener. A reverse
  proxy can negotiate a separate protocol with clients.
- Global ref reachability, the file editor and history formats have different
  byte and row requirements from the bounded package readers. See
  [Git operations](../forge_git/README.md#git-operations). SSH keeps its
  separate forced command and accepted-push accounting.
- Fang’s HTML text helper covers text nodes up to 64 KiB. The web renderer
  also escapes quoted attributes and renders larger pages. Multiline YAML
  form fields use a dedicated decoder because ordinary form values reject
  control characters. The Python runner and scheduler run independently
  from the server and keep their platform-specific execution code.
