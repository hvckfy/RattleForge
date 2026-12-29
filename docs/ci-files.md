# Release files, CI artifacts and caches

## Publish from a reviewed build

A repository writer can start a draft from **Releases → +**. Select an existing
tag or create a tag at a branch tip. Upload files in the release view, then
publish. Uploads are independent. If one fails, inspect the files already
attached before retrying. Readers see published releases, prereleases and the
single latest release. Existing inline attachments remain available.

For automation, the repository owner can generate a separate **release** key
in **Actions → Settings**. This key can change any release in that project.
Use it only in a trusted publishing process. Rotation invalidates the previous
key. The [automation key](automation.md) does not grant publishing access.

The following example assumes a private file outside the checkout containing
one HTTP header, `Authorization: Bearer …`. Supply the expected full commit ID
from the reviewed pipeline. Omitting `branch` requires the existing tag to
resolve to that exact commit, including for annotated tags.

```sh
set -eu
base=https://forge.example/api/v1
: "${RELEASE_HEADER_FILE:?}" "${TAG:?}" "${COMMIT:?}"
call() {
    curl --fail --silent --show-error --header "@$RELEASE_HEADER_FILE" "$@"
}
result=$(call "$base/releases" --data op=create --data state=draft \
    --data-urlencode "tag=$TAG" --data-urlencode "sha=$COMMIT")
id=$(printf '%s' "$result" | jq -er '.id')
sum=$(sha256sum dist/app.zip | cut -d' ' -f1)
call "$base/releases/files?release=$id&name=app.zip" -H 'Expect:' \
    -H "X-RF-SHA256: $sum" -H 'Content-Type: application/octet-stream' \
    -X POST --upload-file dist/app.zip
call "$base/releases?release=$id"
call "$base/releases" --data op=publish --data "release=$id" --data state=latest
```

Use a regular file with a known size so curl can stream it from disk. Disable `Expect: 100-continue` for direct TLS
while [#8](https://github.com/hvckfy/RattleForge/issues/8) is open.

| Method and path under `/api/v1` | Fields and result |
|---|---|
| `GET /releases` | Latest 50 records including drafts, with id, tag, sha and state |
| `GET /releases?release=N` | One release with notes, legacy_filename and files with name, size and sha256 |
| `POST /releases`, `op=create` | tag, sha, optional branch, notes and state. Default state is draft |
| `POST /releases`, `op=update` | release, notes up to 8192 UTF-8 bytes |
| `POST /releases`, `op=publish` | release, state from prerelease, published, latest. Draft is a creation state. Checks the tag again |
| `POST /releases`, `op=attach` | release, run, name. Pins an unexpired ZIP from a successful job at the release SHA and in the same project |
| `POST /releases/files?release=N&name=app.zip` | Raw bytes, required Content-Length, optional X-RF-SHA256. Success returns 204 |
| `GET /releases/files?release=N&name=app.zip` | Byte stream with X-RF-SHA256 |

Metadata writes use URL-encoded fields and return a JSON object with `id`.
Each release supports up to 64 distinct disk files. Use 1–128 ASCII letters,
digits, dots, underscores or hyphens, beginning with a letter or digit.
Duplicate names fail. Pinning an artifact reuses the same bytes and checksum.

An approved tag pipeline can request a [short-lived release credential](automation.md)
with `api_scope: release`. Its target is the reviewed tag and exact commit.
A new attempt requires a fresh credential. Only explicitly granted upstream
artifacts can be attached. Uploading rechecks the grant and tag at completion.

## CI transport

See [workflow syntax](../ci/README.md#file-transfers-and-caching) and
[worker profiles](../runner/NATIVE.md). Successful ordinary native jobs can
save a ZIP64 artifact and a cache. Downstream jobs can fetch bundles only
from direct dependencies selected by the scheduler. A cache hit requires a
successful producer, matching repository, owner, event, PR, ref, runner
label, system and architecture. Use a different label for each trust boundary.
The worker checks the checksum before extracting a download.

The runner requests a file token with `POST /_runner/job-token?id=N&attempt=A`.
This form transfers bundles for a live unprotected pipeline attempt.
Protected jobs with approved imports use the separate `&readonly=1` mode.
That credential permits only downloads of declared artifact dependencies.
It cannot upload files or read caches. Requesting the wrong mode returns 403.
Reissuing the token, revoking the runner, cancelling the run, finishing or
losing the lease ends access. The worker keeps both credentials out of build
scripts. This token cannot publish releases or change project settings.

Open the completed run to download its artifact or use the automation key
with `GET /api/v1/artifacts?run=N`. A linked release file remains available
after the job artifact expires. Logs use separate pages of UTF-8 text with
byte offsets, up to 64 MiB per attempt. Old 64 KiB previews remain readable.

## Disk and time budgets

| Server variable | Default | Maximum |
|---|---:|---:|
| RF_FILE_BYTES | 8589934592 (8 GiB per upload) | 1 TiB |
| RF_REPO_FILE_QUOTA | 34359738368 (32 GiB per project) | 1 PiB |
| RF_CACHE_QUOTA | 8589934592 (8 GiB per project) | 1 PiB |
| RF_ARTIFACT_DAYS | 30 | 3650 |
| RF_CACHE_DAYS | 7 | 3650 |
| RF_FILE_TIMEOUT_SECONDS | 3600 | 86400 |

Set positive integers. The quota counts completed files and reservations.
Two concurrent file streams share the service. Busy transfers return 503.
The server writes into private `RF_DATA/blobs` and verifies SHA-256 by
rereading the staged file. Network transfers hold no SQLite write lock.
The [scheduler](../ci/README.md) removes abandoned uploads, expired caches
and unpinned artifacts in batches. Allow disk headroom for staging, Git,
the database and cleanup. An upstream proxy must permit the chosen body
size and deadlines. The listener write timeout is shared with Git.

`RF_CACHE_QUOTA` limits retained cache bytes within each project. A cache
entry larger than this limit is refused. Opening a cache hit updates its
recency without extending its lifetime. Each verified cache write enforces
the configured limit, including after a reduction. Expired entries go
first, then the least recently used entries. The metadata change and
cleanup queue commit together, so failed uploads leave existing caches
intact. Reservations, artifacts and release files cannot be evicted to
make room. Keep space under `RF_REPO_FILE_QUOTA` for staging a replacement
before eviction.

Back up the entire data directory, including `blobs/`, `repos/` and
`forge.db`, in one consistent snapshot. Restore them together. Keep the
same server keys. Start the server to migrate the schema before starting the
matching scheduler. Use an isolated copy for upgrade tests.
