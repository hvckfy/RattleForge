"""Fail-closed metadata contract shared by capture and offline reporting."""
import hashlib
import math
import re
from pathlib import Path
PROFILE="private HTTPS/1.1 + SQLite on loopback; service 2 CPUs, client 2 CPUs, 2 GiB each"
FORGEJO="17.0.5"
SCHEMA=2
PRODUCTS=("rattleforge","forgejo")
ROSTER=tuple(
    [(name,c,1024) for name in ("tree","blob","history","issues") for c in (1,8)]
    +[(name,1,8) for name in ("create-issue","add-issue-comment")]
    +[("mixed-private-read-and-comment",c,1024) for c in (1,8,16,32)]
    +[(name,1,8) for name in ("fresh-clone","one-commit-push","one-commit-fetch")]
)
MEM_KEYS=("summed_process_tree_rss","app_rss","git_process_rss","cgroup_memory")
def require(value, message):
    if not value:raise ValueError(message)
def exact_int(x,lower=0):
    return type(x) is int and x>=lower
def finite(x,lower=0):
    return type(x) in (float,int) and math.isfinite(x) and x>=lower
def hexid(x,n):
    return isinstance(x,str) and re.fullmatch(r"[a-f0-9]{"+str(n)+"}",x) is not None
def digest(p):
    with Path(p).open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def oci(x):
    return isinstance(x,str) and x.startswith("sha256:") and hexid(x[7:],64)
def identity(doc,sha,run,attempt):
    require(doc["schema"]==SCHEMA and doc["forgejo"]==FORGEJO,"Wrong receipt schema or Forgejo pin")
    require(hexid(doc["workflow_sha"],40) and doc["workflow_sha"]==sha and doc["run"]==run and doc["attempt"]==attempt,"Wrong workflow identity")
    require(isinstance(doc["rattle_tag"],str) and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+([.-][A-Za-z0-9]+)*",doc["rattle_tag"]),"Invalid release tag")
    require(doc["rattle_commit"]==doc["tag_commit"] and hexid(doc["tag_commit"],40),"Release/tag commit mismatch")
    asset="rattleforge-"+doc["rattle_tag"]+"-linux-amd64.tar.gz"
    require(doc["server_archive"]==asset and set(doc["sizes"])==set(PRODUCTS+(asset,)),"Wrong release inputs")
    for record in doc["sizes"].values():
        require(exact_int(record["bytes"],1) and hexid(record["sha256"],64),"Invalid acquisition hash/size")
    require(doc["release_digest"]=="sha256:"+doc["sizes"][asset]["sha256"],"Archive digest mismatch")
    require(oci(doc["common_image_id"]) and isinstance(doc["base"],str) and doc["base"].split("@")[0] in ("debian","docker.io/library/debian","library/debian") and oci(doc["base"].split("@")[-1]),"Missing runtime image pin")
    require(isinstance(doc["git"],str) and doc["git"].startswith("git version "),"Missing Git identity")
def roster_key(row):
    require(type(row["scenario"]) is str and exact_int(row["concurrency"],1) and exact_int(row["count"],1),"Malformed window key")
    return (row["scenario"],row["concurrency"],row["count"])
def receipt(row, expected, phase):
    require(row["phase"]==phase and roster_key(row)==expected,"Unexpected or incomplete window receipt")
def timed(row, expected):
    receipt(row,expected,"done")
    n=expected[2]
    require(exact_int(row["n"],1) and row["n"]==n,"Wrong operation count")
    for k in ("seconds","ops_per_second","client_cpu_fraction"):
        require(finite(row[k]),"Invalid client metric")
    require(row["seconds"]>0 and row["ops_per_second"]>0 and row["client_cpu_fraction"]<=1.05,"Invalid throughput/client utilization")
    require(math.isclose(row["ops_per_second"],n/row["seconds"],rel_tol=1e-10),"Throughput/count discrepancy")
    samples=row["latencies_ms"]
    require(type(samples) is list and len(samples)==n and all(finite(v) and v<=1000*row["seconds"]+0.001 for v in samples),"Missing or invalid latency samples")
def memory(row,allow_short=False):
    require(exact_int(row["cpu_us"]) and row["sample_period_ms"]==50 and exact_int(row["sample_count"],2),"Invalid CPU/RSS window")
    span,gap=row["sample_span_seconds"],row["max_sample_gap_seconds"]
    require(finite(span) and span>0 and finite(gap) and 0<gap<=0.25 and gap<=span,"Invalid RSS temporal coverage")
    if row["rss_status"]=="too_short":
        # A healthy start/end sample and continuous CPU/latency interval
        # can survive a very short operation window; not a missing or failed sampler.
        require(allow_short and row["sample_count"]==2 and span<0.15,"Unexpected missing RSS observation")
        require(all(row[k+s] is None for k in MEM_KEYS for s in ("_median_bytes","_sampled_peak_bytes")),"Invented RSS in undersampled window")
        return
    require(row["rss_status"]=="sampled" and row["sample_count"]>=3 and span>=0.05,"Insufficient RSS temporal coverage")
    for k in MEM_KEYS:
        a,b=row[k+"_median_bytes"],row[k+"_sampled_peak_bytes"]
        require(finite(a) and exact_int(b) and a<=b,"Invalid RSS metric")
    require(row["app_rss_median_bytes"]>0 and row["cgroup_memory_median_bytes"]>0,"Service residency not observed")
    require(row["summed_process_tree_rss_sampled_peak_bytes"]>=max(row["app_rss_sampled_peak_bytes"],row["git_process_rss_sampled_peak_bytes"]),"Inconsistent RSS sums")
def disk(row):
    require(set(row)=={"apparent_bytes","allocated_bytes"} and all(exact_int(v,1) for v in row.values()),"Missing data footprint receipt")
