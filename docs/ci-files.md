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
call "$base/releases/files?release=$id&name=app.zip" \
    -H "X-RF-SHA256: $sum" -H 'Content-Type: application/octet-stream' \
    -X POST --upload-file dist/app.zip
call "$base/releases?release=$id"
call "$base/releases" --data op=publish --data "release=$id" --data state=latest
```

Use a regular file with a known size so curl can stream it from disk.
A direct HTTP/1.1 client can send `Expect: 100-continue`. The server checks
the credential, transfer slot, size and quota before accepting the body.
A reverse proxy may send its own interim response. Disable request and
response buffering on the proxy for end-to-end streaming.

| Method and path under `/api/v1` | Fields and result |
|---|---|
| `GET /releases` | Latest 50 records including drafts, with id, tag, sha and state |
| `GET /releases?release=N` | One release with notes, legacy_filename and files with name, size and sha256 |
| `POST /releases`, `op=create` | tag, sha, optional branch, notes and state. Default state is draft |
| `POST /releases`, `op=update` | release, notes up to 8192 UTF-8 bytes |
| `POST /releases`, `op=publish` | release, state from prerelease, published, latest. Draft is a creation state. Checks the tag again |
| `POST /releases`, `op=attach` | release, run, name. Pins an unexpired ZIP from a successful job at the release SHA and in the same project |
| `POST /releases/files?release=N&name=app.zip` | Raw bytes, required Content-Length, optional X-RF-SHA256. Success returns 204 |
| `GET` or `HEAD /releases/files?release=N&name=app.zip` | Byte stream with X-RF-SHA256 |

Metadata writes use URL-encoded fields and return a JSON object with `id`.
Each release supports up to 64 distinct disk files. Use 1–128 ASCII letters,
digits, dots, underscores or hyphens, beginning with a letter or digit.
Duplicate names fail. Pinning an artifact reuses the same bytes and checksum.

An approved tag pipeline can request a [short-lived release credential](automation.md)
with `api_scope: release`. Its target is the reviewed tag and exact commit.
A new attempt requires a fresh credential. Only explicitly granted upstream
artifacts can be attached. Uploading rechecks the grant and tag at completion.

## Stream and resume

The release file, artifact and runner blob URLs accept GET and HEAD. The
server selects a pinned file version after checking access. It returns
`Content-Length`, `Accept-Ranges: bytes`, a quoted strong `ETag` and
`X-RF-SHA256` for the **whole file**. HEAD returns full metadata without
reading the payload. Matching `If-None-Match` returns 304.

For a partial download, send one `Range: bytes=OFFSET-` and the original
quoted ETag in `If-Range`. Append only on 206 with a matching
`Content-Range`. A stale validator returns 200 with a fresh full body.
Replace the partial copy in that case. An unsatisfiable range returns 416
with `Content-Range: bytes */SIZE`. Verify the assembled SHA-256.

For release uploads, prefer raw bytes. The same URL accepts a strict
`multipart/form-data` body with a simple unquoted boundary, one binary
part named `file` and a final CRLF. Include `X-RF-File-Bytes` with the
exact payload size. The query parameter `name` sets the release filename.
The server ignores the part filename. The wire limit allows up to 2 KiB
for framing within the 1 TiB hard ceiling.

To resume a release upload with a release key or a scoped job token:

1. POST a contiguous part to `/api/v1/releases/files?release=N&name=app.zip`.
   Use the raw part length for `Content-Length`, `Content-Range: bytes 0-1048575/2097152`
   for the first MiB of a 2 MiB file and `X-RF-SHA256` for the entire object.
   Every accepted part returns 204. Only the last part can publish the file.
2. After an interruption use `GET /api/v1/releases/uploads?release=N&name=app.zip`
   with the same credential. Check `size` and `sha256`, then use `offset` as
   the next byte. A request still writing returns 409. If no continuation
   exists (404), check the release metadata for a completed upload first.
3. Continue at the exact offset with the same digest, name, release and
   total length. Concurrent or overlapping writes return 409. A full digest
   mismatch returns 422 and discards the reservation. A revoked credential
   cannot continue or finalize a transfer.

Each continuation reserves the full size once. The service keeps at most
32 active or paused continuations. Each retains its SHA-256 state in memory
and one open, unnamed file for `RF_FILE_TIMEOUT_SECONDS` from the first
request. A timer releases expired drafts even without traffic. Start again
from zero after expiry or a server restart. The scheduler clears abandoned
quota reservations after their cleanup deadline. Ordinary uploads and
multipart uploads discard their reservations on interruption.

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
| RF_FILE_TRANSFERS | 2 | 64 |
| RF_FILE_BYTES | 8589934592 (8 GiB per upload) | 1 TiB |
| RF_REPO_FILE_QUOTA | 34359738368 (32 GiB per project) | 1 PiB |
| RF_CACHE_QUOTA | 8589934592 (8 GiB per project) | 1 PiB |
| RF_ARTIFACT_DAYS | 30 | 3650 |
| RF_CACHE_DAYS | 7 | 3650 |
| RF_FILE_TIMEOUT_SECONDS | 3600 | 86400 |

Set positive integers. The quota counts completed files and reservations.
File uploads and downloads share one pool of dedicated workers. Its
capacity is independent of the Git budget. Busy transfers return 503.
The slot stays charged while either the transport or its worker is active.
The configured lifetime bounds the whole transfer. Admission and final
publication each have up to 30 seconds. A download can stall for at most
60 seconds between writes. Shorter configured lifetimes take precedence.
Each worker hashes accepted bytes once as it writes to a staging object.
Only the final grant check and successful metadata transaction make that
object visible. Network transfers hold no SQLite write lock.

### Storage and upgrades

The [Fang Linux adapter](https://github.com/hvckfy/Rattle-Fang/tree/eb3c0179/packages/fang-files/linux)
requires Linux x86-64, a stable procfs, `openat2`, `O_TMPFILE`, `fsync`
and hard-link publication on a local filesystem. Use a canonical absolute
`RF_DATA` path. The service creates `RF_DATA/blobs` with mode 0700. Keep it
owned by the service user and keep all ancestors under operator control.
Never mount a writable runner workspace into this tree.

The server pins the directory at startup. Uploads write to unnamed inodes.
After sealing and validating a file the server links it as `object-<id>`
with mode 0400. An existing name prevents publication. Each download
reads from one open snapshot, including after a rename or unlink.

For an upgrade, stop both the old server and scheduler and take a consistent
backup before starting the new server. Startup migrates committed numeric
files in place using hard links. No second copy of the object is needed.
After an interruption restart the same version. It recognizes an unfinished
link or verifies the remaining object against the stored SHA-256. If the
names conflict or permissions are invalid, check the backup and repair the
directory offline. To roll back, restore the database and files together.

The filesystem link and SQLite commit are separate. A crash between them
can leave an object without a committed record. Reconcile such names
offline against the backup. Cleanup skips unpublished names and checks
the identity of the open directory against the server's startup record.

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


## Verify large transfers

On a disposable Linux host with `sha256sum` and at least 11 GiB free in
the temporary directory, run the extended smoke test:

```sh
RF_SMOKE_LARGE_FILES=1 python3 tests/smoke.py bazel-bin/rattleforge
```

It uploads and downloads two files concurrently at each size (100 MiB
and 5 GiB per client), compares whole-object digests with `sha256sum`
and reports sampled idle and peak server RSS in KiB. The ordinary smoke
test covers binary and empty uploads, multipart framing, resumption,
range validators, slot exhaustion, disconnect cleanup, access denial,
directory pinning and two restarts across legacy and interrupted migrations.
