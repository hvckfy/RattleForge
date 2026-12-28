#!/usr/bin/env bash
# Network only during public-release acquisition and image build, never for workload traffic.
set -Eeuo pipefail
# Do not replay upstream HTTP, signature-tool, image or package output into Actions.
exec 3>&2
stage=preflight
trap 'printf "Preparation failed: %s\\n" "$stage" >&3' ERR
exec >/dev/null 2>&1
umask 077
export LC_ALL=C
[[ $(uname -sm) == 'Linux x86_64' ]]
[[ ${RATTLE_RELEASE-} =~ ^v[0-9]+\.[0-9]+\.[0-9]+([.-][A-Za-z0-9]+)*$ ]]
mkdir "$RUNNER_TEMP/forge-input" bench-output
cd "$RUNNER_TEMP/forge-input"
f=17.0.5
asset="rattleforge-${RATTLE_RELEASE}-linux-amd64.tar.gz"
stage=rattleforge_release_metadata
# A just-published tag or asset can briefly return an HTTP error. Only retry
# acquisition. Digest, revision and signature checks still fail immediately.
get() { curl --connect-timeout 15 --max-time 150 --max-filesize 536870912 --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 2 --retry-all-errors --retry-delay 5 --retry-max-time 170 -o "$1" "$2"; }
get release.json "https://api.github.com/repos/hvckfy/RattleForge/releases/tags/$RATTLE_RELEASE"
digest=$(jq -er --arg f "$asset" --arg tag "$RATTLE_RELEASE" 'select(.draft == false and .tag_name == $tag) | [.assets[] | select(.name==$f) | .digest] | select(length==1) | .[0] | select(type=="string")' release.json)
[[ $digest =~ ^sha256:[a-f0-9]{64}$ ]]
stage=rattleforge_release_archive
get "$asset" "https://github.com/hvckfy/RattleForge/releases/download/$RATTLE_RELEASE/$asset"
stage=rattleforge_release_digest
printf '%s  %s\n' "${digest#sha256:}" "$asset" | sha256sum -c -
# Select exact regular members, never extract arbitrary paths or links.
python3 - "$asset" <<'PY'
import os, re, sys, tarfile
from pathlib import Path
src=sys.argv[1]
base=src.removesuffix(".tar.gz")
with tarfile.open(src,"r:gz") as archive:
    for member_name, dest, upper in [(base+"/REVISION","revision",41),(base+"/bin/rattleforge","rattleforge",268435456)]:
        members=[m for m in archive.getmembers() if m.name==member_name]
        assert len(members)==1 and members[0].isreg() and 0<members[0].size<=upper
        data=archive.extractfile(members[0]).read(upper+1)
        assert len(data)==members[0].size
        Path(dest).write_bytes(data)
PY
stage=rattleforge_tag_identity
get tag_commit.json "https://api.github.com/repos/hvckfy/RattleForge/commits/$RATTLE_RELEASE"
# This endpoint resolves lightweight and annotated release tags to commits.
# Exactly one archival revision line; never accept an extra or foreign line.
python3 - <<'PY'
import json,re
from pathlib import Path
revision=Path('revision').read_bytes()
assert re.fullmatch(rb'[a-f0-9]{40}\n',revision)
tag=json.loads(Path('tag_commit.json').read_text())['sha']
assert re.fullmatch(r'[a-f0-9]{40}',tag) and revision.decode().strip()==tag
PY
stage=forgejo_signed_release
furl="https://code.forgejo.org/forgejo/forgejo/releases/download/v$f/forgejo-$f-linux-amd64"
get forgejo "$furl"
get forgejo.asc "$furl.asc"
export GNUPGHOME
GNUPGHOME=$(mktemp -d)
finger=EB114F5E6C0DC2BCDD183550A4B61A2DC5923710
timeout 60 gpg --batch --keyserver hkps://keys.openpgp.org --recv-keys "$finger"
gpg --batch --export "$finger" > release-key.gpg
timeout 45 gpgv --keyring "$PWD/release-key.gpg" forgejo.asc forgejo
chmod 755 forgejo rattleforge
# The exact OCI digest and installed Git version are saved in the run artifact.
stage=common_runtime_image
timeout 240 docker pull --platform linux/amd64 debian:trixie-slim
base=$(docker image inspect debian:trixie-slim -f '{{index .RepoDigests 0}}')
timeout 480 docker build --platform linux/amd64 --build-arg "BASE=$base" --build-arg "BENCH_UID=$(id -u)" --build-arg "BENCH_GID=$(id -g)" -t forge-compare-local "$GITHUB_WORKSPACE/bench/forgejo"
export BENCH_BASE="$base" RF_FILE="$asset" RF_DIGEST="$digest"
stage=identity_receipt
python3 - <<'PY'
import os, json, hashlib, subprocess, sys
from pathlib import Path
out=Path(os.environ["GITHUB_WORKSPACE"])/"bench-output"
sys.path.insert(0,str(Path(os.environ["GITHUB_WORKSPACE"])/"bench/forgejo"))
from protocol import SCHEMA, identity

def sha(p):
    with open(p,"rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()
sizes={p:{"bytes":os.stat(p).st_size,"sha256":sha(p)} for p in ["rattleforge","forgejo",os.environ["RF_FILE"]]}
host=lambda *args: subprocess.check_output(args,text=True,timeout=60,stderr=subprocess.DEVNULL).strip()
data=dict(schema=SCHEMA,run=os.environ["GITHUB_RUN_ID"],attempt=os.environ["GITHUB_RUN_ATTEMPT"],release_digest=os.environ["RF_DIGEST"],tag_commit=json.loads(Path("tag_commit.json").read_text())["sha"],rattle_tag=os.environ["RATTLE_RELEASE"], rattle_commit=Path("revision").read_text().strip(),
    forgejo="17.0.5", workflow_sha=os.environ["GITHUB_SHA"], sizes=sizes,base=os.environ["BENCH_BASE"],
    server_archive=os.environ["RF_FILE"], git=host("docker","run","--rm","--network","none","forge-compare-local","git","--version"),
    common_image_id=host("docker","image","inspect","forge-compare-local","-f","{{.Id}}"))
identity(data,os.environ["GITHUB_SHA"],os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_RUN_ATTEMPT"])
(out/"identity.json").write_text(json.dumps(data,indent=2,allow_nan=False))
PY
stage=published_size_receipts
python3 "$GITHUB_WORKSPACE/bench/forgejo/size.py" "$RATTLE_RELEASE"
