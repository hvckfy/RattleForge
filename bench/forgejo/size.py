"""Report OCI and native packaging as different quantities, no server execution."""
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
from protocol import digest
def common_gzip(p):
    with tempfile.TemporaryFile() as tmp,open(p,'rb') as src:
        with gzip.GzipFile(filename="", mode="wb", fileobj=tmp, compresslevel=6, mtime=0) as out:
            shutil.copyfileobj(src,out)
        return tmp.tell()
def manifest(target):
    raw=sp.check_output(["docker","buildx","imagetools","inspect","--raw",target],timeout=45,stderr=sp.DEVNULL)
    return json.loads(raw)
def image(name,tag):
    try:
        index=manifest(name+":"+tag)
        digest=None
        if "manifests" in index:
            leaf=[x["digest"] for x in index["manifests"] if x.get("platform",{}).get("os")=="linux" and x["platform"].get("architecture")=="amd64"]
            if len(leaf)!=1: return {"status":"ambiguous linux/amd64 manifest"}
            digest=leaf[0]; doc=manifest(name+"@"+digest)
        else:
            # Do not silently attribute a single-platform manifest to amd64 without inspecting its config.
            return {"status":"platform not verified; intentionally omitted"}
        layers={v["digest"]:v for v in doc["layers"]}
        return {"requested":name+":"+tag,"amd64_manifest":digest,"registry_layer_bytes":sum(x["size"] for x in layers.values()),
            "layer_media_types":sorted({v["mediaType"] for v in layers.values()}),"config_bytes":doc["config"]["size"]}
    except (KeyError,ValueError,sp.SubprocessError):return {"status":"not available"}
files={}
for name,repo,tag in (("rattleforge","ghcr.io/hvckfy/rattleforge",sys.argv[1]),("forgejo","codeberg.org/forgejo/forgejo","17.0.5")):
    files[name]={"server_binary_bytes":os.stat(name).st_size,"normalized_gzip6_binary_bytes":common_gzip(name),"official_oci":image(repo,tag)}
root=Path(os.environ["GITHUB_WORKSPACE"])/"bench-output"
(root/"footprint.json").write_text(json.dumps({"identity_sha256":digest(root/"identity.json"),"products":files},indent=2,allow_nan=False))
