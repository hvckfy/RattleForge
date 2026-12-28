"""A complete paired descriptive screen, never a regression gate or universal ranking."""
import json
import math
import os
from pathlib import Path
from statistics import median
import sys
from protocol import SCHEMA,PROFILE,PRODUCTS,ROSTER,identity,hexid,digest,require,exact_int,finite,roster_key,timed,memory,disk
from kanban_probe import validate_probe
OUT=Path("bench-output")
def obj(pairs):
    out={}
    for k,v in pairs:
        require(k not in out,"Duplicate receipt property")
        out[k]=v
    return out
def bad_constant(_):
    raise ValueError("Nonfinite receipt")
def read(p):return json.loads(p.read_text(),object_pairs_hook=obj,parse_constant=bad_constant)
def q(samples,f):
    return sorted(samples)[max(0,math.ceil(f*len(samples))-1)]
def validate_limits(row,wanted):
    require(row["requested_cpu_ids"]==wanted and row["cpuset_effective"]==wanted and row["pid_allowed_cpu_ids"]==wanted,"Incorrect effective affinity")
    require(type(row["cpu_max"]) is str and row["cpu_max"].split()[0]=="max","Unexpected CPU quota")
    require(row["requested_memory_bytes"]==row["memory_max_bytes"]==2**31 and row["memory_swap_max_bytes"]==0 and row["pids_max"]==256,"Incorrect memory/process limits")
def check_row(row,idx,pname,facts,source,cpus):
    require(row["schema"]==SCHEMA and row["complete"] is True and row["block"]==idx and row["product"]==pname,"Wrong block identity")
    require(row["identity_sha256"]==source and row["binary_sha256"]==facts["sizes"][pname]["sha256"],"Wrong binary receipt")
    require(row["runtime_image"]==facts["common_image_id"] and row["git"]==facts["git"],"Wrong runtime or Git receipt")
    require(hexid(row["fixture_oid"],40),"Invalid fixture identity")
    validate_limits(row["limits"]["server"],cpus[:2]);validate_limits(row["limits"]["client"],cpus[2:4])
    require(finite(row["dispatch_to_ready_ms"]) and row["dispatch_to_ready_ms"]>0,"Invalid startup time")
    memory(row["idle"]);require(row["idle"]["sample_span_seconds"]>=4.9,"Short idle observation")
    disk(row["seeded_data"]);disk(row["final_data"])
    require(type(row["windows"]) is list and tuple(roster_key(w) for w in row["windows"])==ROSTER,"Incomplete, duplicate, or unexpected measurement windows")
    for w,key in zip(row["windows"],ROSTER):
        require(w["postcondition"]=="verified","Missing successful semantic verification")
        timed(w,key);memory(w,allow_short=(key[2]==8))
        require(w["cpu_us"]>0 and w["sample_span_seconds"]+0.001>=w["seconds"],"Measurement does not cover operation interval")
def describe(row):
    x=row["latencies_ms"]; n=len(x)
    def mib(k):
        value=row[k+"_sampled_peak_bytes"]
        return None if value is None else value/1048576
    return {"ops_s":row["ops_per_second"],"p50_ms":q(x,.5),
        "p95_ms":q(x,.95) if n>=100 else None, "p99_ms":q(x,.99) if n>=1000 else None,
        "cpu_us_per_op":row["cpu_us"]/n,"tree_rss_mib":mib("summed_process_tree_rss"),
        "app_rss_mib":mib("app_rss"),
        "git_process_rss_mib":mib("git_process_rss"),
        "whole_cgroup_peak_mib":mib("cgroup_memory")}
def baseline(row):
    idle=row["idle"]
    return {"ready_ms":row["dispatch_to_ready_ms"],"idle_cpu_us_per_sec":idle["cpu_us"]/idle["sample_span_seconds"],
        "idle_rss_mib":idle["summed_process_tree_rss_median_bytes"]/1048576,"idle_app_rss_mib":idle["app_rss_median_bytes"]/1048576,
        "idle_cgroup_mib":idle["cgroup_memory_median_bytes"]/1048576,
        "initial_allocated_disk_bytes":row["seeded_data"]["allocated_bytes"],
        "initial_apparent_disk_bytes":row["seeded_data"]["apparent_bytes"],
        "final_allocated_disk_bytes":row["final_data"]["allocated_bytes"],
        "final_apparent_disk_bytes":row["final_data"]["apparent_bytes"]}
def main():
    source=digest(OUT/"identity.json");facts=read(OUT/"identity.json")
    identity(facts,os.environ["GITHUB_SHA"],os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_RUN_ATTEMPT"])
    manifest=read(OUT/"environment.json"); require(manifest["schema"]==SCHEMA and manifest["identity_sha256"]==source and manifest["profile"]==PROFILE,"Wrong environment receipt")
    require(manifest["workflow_sha"]==facts["workflow_sha"] and manifest["run"]==facts["run"] and manifest["attempt"]==facts["attempt"] and manifest["image_id"]==facts["common_image_id"],"Mismatched environment provenance")
    orders=manifest["orders"]
    require(type(orders) is list and len(orders)==4 and orders.count(list(PRODUCTS))==2 and orders.count(list(reversed(PRODUCTS)))==2,"Four balanced pairs required")
    cpus=manifest["cpus"];require(type(cpus) is list and len(cpus)>=4 and all(exact_int(x) for x in cpus) and cpus==sorted(set(cpus)),"Invalid runner CPU inventory")
    for name in ("cpuinfo","kernel"):require(type(manifest[name]) is str and bool(manifest[name]),"Missing host identity")
    expected={f"{i:02d}-{p}.json" for i in range(len(orders)) for p in PRODUCTS}
    require({p.name for p in OUT.glob("*.json")}==expected|{"identity.json","environment.json","footprint.json"},"Incomplete or unexpected measurement file set")
    footprint=read(OUT/"footprint.json")
    require(footprint["identity_sha256"]==source and set(footprint["products"])==set(PRODUCTS),"Mismatched size receipt")
    for p,r in footprint["products"].items():
        require(r["server_binary_bytes"]==facts["sizes"][p]["bytes"] and exact_int(r["normalized_gzip6_binary_bytes"],1),"Wrong executable size receipt")
        image=r["official_oci"]
        if "status" in image:require(type(image["status"]) is str and bool(image["status"]),"Invalid unavailable OCI receipt")
        else:
            require(type(image["amd64_manifest"]) is str and image["amd64_manifest"].startswith("sha256:") and hexid(image["amd64_manifest"][7:],64)
                and exact_int(image["registry_layer_bytes"],1) and exact_int(image["config_bytes"],1),"Invalid OCI size receipt")
    pairs=[];groups={};first_oid=None;first_limits=None;baselines=[];rss_unavailable=[];kanban=[]
    require(type(manifest["kanban_probe"]) is bool,"Missing diagnostic flag")
    for i,order in enumerate(orders):
        data={s:read(OUT/f"{i:02d}-{s}.json") for s in order}
        for s,row in data.items():
            check_row(row,i,s,facts,source,cpus)
            if manifest["kanban_probe"]:
                # This lane is explicitly non-ranking. Invalid diagnostics do not
                # erase complete, unrelated paired benchmark receipts.
                try:e=validate_probe(s,row["kanban_probe"])
                except Exception:e={"status":"kanban_probe_unavailable","timed":False}
                kanban.append({"pair":i,"product":s,"evidence":e})
            if first_oid is None:first_oid=row["fixture_oid"];first_limits=row["limits"]
            require(row["fixture_oid"]==first_oid and row["limits"]==first_limits,"Fixture or limits differ across pairs")
        a,b=(data[k] for k in PRODUCTS)
        baselines.append({"pair":i,"rattleforge":baseline(a),"forgejo":baseline(b)})
        for key,x,y in zip(ROSTER,a["windows"],b["windows"]):
            k=key[:2];u,v=describe(x),describe(y)
            eligible=max(x["client_cpu_fraction"],y["client_cpu_fraction"]) < .8
            pairs.append({"pair":i,"scenario":k[0],"concurrency":k[1],"rattleforge":u,"forgejo":v,"client_headroom":eligible,
                "rattleforge_rss_status":x["rss_status"],"forgejo_rss_status":y["rss_status"]})
            if "too_short" in (x["rss_status"],y["rss_status"]):
                rss_unavailable.append({"pair":i,"scenario":k[0],"concurrency":k[1],"reason":"operation window too short for periodic RSS sampling"})
            if eligible: groups.setdefault(k,[]).append((u,v))
    # Do not silently drop entire scenarios or pairs. Rank only a complete paired
    # window; explicitly list ineligible comparisons separately.
    summary=[];unqualified=[]
    groups[("seeded-baseline",0)]=[(b["rattleforge"],b["forgejo"]) for b in baselines]
    for k in [x[:2] for x in ROSTER]+[("seeded-baseline",0)]:
        vs=groups.get(k,[])
        if len(vs)!=4:
            unqualified.append({"scenario":k[0],"concurrency":k[1],"reason":"client CPU headroom failed in at least one pair"})
            continue
        for m in vs[0][0]:
            nums=[(a[m],b[m]) for a,b in vs if a[m] is not None and b[m] is not None]
            if len(nums)!=4:continue
            require(all(finite(a) and finite(b) for a,b in nums),"Invalid summary value")
            ratios=[(a/b-1)*100 for a,b in nums if b>0]
            summary.append({"scenario":k[0],"concurrency":k[1],"metric":m,"rf_median":median(a for a,b in nums),
                "forgejo_median":median(b for a,b in nums),"median_paired_difference_pct":median(ratios) if len(ratios)==4 else None,
                "observed_paired_range_pct":[min(ratios),max(ratios)] if len(ratios)==4 else None})
    result={"schema":SCHEMA,"identity_sha256":source,"pairs":pairs,"seeded_baselines":baselines,"footprint":footprint,
        "descriptive_only":summary,"unqualified":unqualified,"rss_unavailable":rss_unavailable,"kanban":{"comparison":"N/A: equivalent Forgejo card provisioning/move unverified","diagnostics":kanban},"excluded":["kanban","ssh","lfs","large pack","browser rendering"]}
    (OUT/"paired.json").write_text(json.dumps(result,indent=2,allow_nan=False))
    with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as out:
        print("### Paired loopback comparison\n",file=out)
        print("Linux AMD64, same Git and SQLite workload; four independently seeded pairs on one VM. Descriptive only.",file=out)
        print("\n|Scenario|Clients|Metric|RattleForge|Forgejo|Paired change|\n|---|---:|---|---:|---:|---:|",file=out)
        for r in summary:
            delta=r["median_paired_difference_pct"];value="N/A" if delta is None else f"{delta:+.1f}%"
            clients=r["concurrency"] or "—"
            print(f"|{r['scenario']}|{clients}|{r['metric']}|{r['rf_median']:.3f}|{r['forgejo_median']:.3f}|{value}|",file=out)
        print("\nActual executable, normalized gzip, archive and published OCI bytes are separate; see the attached footprint receipt.",file=out)
        print("P99 is omitted below 1,000 observations per window. Kanban: N/A; equivalent Forgejo project-board fixture not yet verified.",file=out)
        if kanban:print("Optional untimed Kanban diagnostics are attached; their results do not affect the baseline.",file=out)
        if rss_unavailable:
            unavailable=sorted({f"{r['scenario']} / {r['concurrency']}" for r in rss_unavailable})
            print("\\nRSS unavailable (short windows, not ranked): "+", ".join(unavailable),file=out)
        if unqualified:
            print("\nNot qualified (client CPU): "+", ".join(f"{r['scenario']} / {r['concurrency']}" for r in unqualified),file=out)
if __name__=="__main__":
    try:main()
    except Exception:
        print("Report rejected: missing or invalid paired identity, measurement, or size receipt.",file=sys.stderr)
        raise SystemExit(1) from None
