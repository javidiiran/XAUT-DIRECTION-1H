#!/usr/bin/env python3
"""Run Kraken motor 3 as ten pump shards and ten dump shards, then merge checkpoints."""
from __future__ import annotations
import csv, json, math, os, shutil, statistics, subprocess, sys, hashlib
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
BASE=Path(os.getenv("INDICATOR_OUTPUT","event_indicator_output"))
SOURCE=Path(os.getenv("SOURCE_OUTPUT","research_output"))
NAMES=("large_trade_volume","cvd","order_book_imbalance","liquidity_pulling",
       "buy_sell_volume_ratio","trade_count_delta","rvol","open_interest_delta",
       "vpin","atr_expansion")
STUDY_VERSION=4
PERCENT_CHANGE_NAMES=frozenset(("large_trade_volume","buy_sell_volume_ratio","rvol","vpin","atr_expansion"))

def indicator_percent_change(name,before,after):
    if name not in PERCENT_CHANGE_NAMES or before is None or after is None or before<=1e-12:
        return None
    return (after/before-1.0)*100.0

SNAPSHOT_LABELS=("10h_before_main_move","when_move_reaches_3pct")
SCRIPT=ROOT/"research"/"run_compact_event_indicator_timeline.py"

def number(value):
    try:
        result=float(value)
        return result if math.isfinite(result) else None
    except (TypeError,ValueError):
        return None

def completed_event_count(report,direction):
    """Read the direction-specific completed-event counter from a shard report."""
    field = "pump_events_with_two_snapshots" if direction == "up" else "dump_events_with_two_snapshots"
    return int(report.get(field, report.get("events_with_two_snapshots_completed", 0)) or 0)


def reset_merged_directory(directory):
    """Remove stale merged CSVs while preserving per-event shard checkpoints."""
    directory.mkdir(parents=True, exist_ok=True)
    for old_file in directory.glob("*.csv"):
        old_file.unlink()


def valid_checkpoint_rows(rows,event_id,direction):
    if len(rows)!=2:
        return False
    if [row.get("snapshot") for row in rows]!=list(SNAPSHOT_LABELS):
        return False
    for row in rows:
        if row.get("event_id")!=event_id or row.get("direction")!=direction:
            return False
        if row.get("study_version")!=str(STUDY_VERSION):
            return False
        if any(name not in row for name in NAMES):
            return False
    return True

def shard_collection_execution_complete(summary):
    """True when every event with a valid discovery window has two saved snapshots.

    Discovery events lacking historical 5m candles remain explicit exclusions in
    the partial coverage manifest; they are not misreported as a Motor 3 failure.
    """
    return (
        not summary.get("motor3_shard_failures")
        and int(summary.get("events_with_two_snapshots_completed", 0))
            == int(summary.get("events_with_valid_two_snapshot_windows", 0))
        and len(summary.get("coverage", {})) == int(summary.get("qualifying_events_total", 0))
        and int(summary.get("records_completed", 0))
            == 2 * int(summary.get("events_with_two_snapshots_completed", 0))
    )


def publish_merged_outputs():
    """Persist the merged shard bundle once, after all workers have stopped."""
    if os.getenv("GITHUB_ACTIONS") != "true":
        return None
    try:
        subprocess.run(["git","config","user.name","github-actions[bot]"],check=True,
                       stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
        subprocess.run(["git","config","user.email","41898282+github-actions[bot]@users.noreply.github.com"],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
        subprocess.run(["git","add","-f","-A","--",str(BASE)],check=True,
                       capture_output=True,text=True)
        changed=subprocess.run(["git","diff","--cached","--quiet"])
        if changed.returncode==0:
            print("MOTOR3_PUBLISH unchanged",flush=True)
            return True
        if changed.returncode!=1:
            raise RuntimeError("git diff --cached failed")
        subprocess.run(["git","commit","-m","Persist merged pump-dump event snapshots"],
                       check=True,capture_output=True,text=True)
        subprocess.run(["git","fetch","origin","main"],check=True,capture_output=True,text=True)
        subprocess.run(["git","rebase","origin/main"],check=True,capture_output=True,text=True)
        subprocess.run(["git","push","origin","HEAD:main"],check=True,capture_output=True,text=True)
        return True
    except subprocess.CalledProcessError as exc:
        detail=(exc.stderr or exc.stdout or str(exc))[-2000:]
        print(f"MOTOR3_PUBLISH_ERROR command={exc.cmd!r} detail={detail}",flush=True)
        try:
            subprocess.run(["git","rebase","--abort"],check=False,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return False
    except Exception as exc:
        print(f"MOTOR3_PUBLISH_ERROR {type(exc).__name__}: {exc}",flush=True)
        return False


def main():
    if not (SOURCE/"walk_forward_report.json").is_file():
        raise SystemExit("Motor 1/2 output missing: research_output/walk_forward_report.json")
    shard_results=[]
    failures=[]
    # Reuse any previously published per-event checkpoint by routing it to
    # the same deterministic direction/shard before starting network work.
    for direction,label in (("up","pump"),("down","dump")):
        old_dir=BASE/label
        if old_dir.is_dir():
            for old_file in old_dir.glob("*.csv"):
                try:
                    with old_file.open(newline="",encoding="utf-8") as handle:
                        old_rows=list(csv.DictReader(handle))
                    if len(old_rows)!=2 or old_rows[0].get("direction") not in (direction,label):
                        continue
                    event_id=str(old_rows[0].get("event_id",""))
                    if not event_id:
                        continue
                    index=int(hashlib.sha256(event_id.encode()).hexdigest(),16)%10
                    shard_dir=BASE/"shards"/label/f"part_{index+1:02d}"/label
                    shard_dir.mkdir(parents=True,exist_ok=True)
                    target=shard_dir/old_file.name
                    if not target.exists():
                        shutil.copy2(old_file,target)
                except (OSError,csv.Error):
                    continue
    for direction,label in (("up","pump"),("down","dump")):
        for index in range(10):
            shard=BASE/"shards"/label/f"part_{index+1:02d}"
            env=os.environ.copy()
            env.update({"SOURCE_OUTPUT":str(SOURCE),
                        "INDICATOR_OUTPUT":str(shard),
                        "INDICATOR_DIRECTION":direction,
                        "INDICATOR_SHARD_INDEX":str(index),
                        "INDICATOR_SHARD_COUNT":"10"})
            print(f"MOTOR3_SHARD_START direction={label} part={index+1}/10",flush=True)
            result=subprocess.run([sys.executable,"-u",str(SCRIPT)],cwd=ROOT,env=env)
            coverage_path=shard/"coverage.json"
            if result.returncode!=0 or not coverage_path.is_file():
                failure={"direction":label,"part":index+1,"returncode":result.returncode,
                         "reason":"shard process failed or coverage checkpoint missing"}
                failures.append(failure)
                shard_results.append({"direction":label,"part":index+1,"status":"failed",
                                      "events_total":0,"records_completed":0,"failure":failure})
                print(f"MOTOR3_SHARD_FAILED direction={label} part={index+1}/10",flush=True)
                continue
            report=json.loads(coverage_path.read_text(encoding="utf-8"))
            shard_results.append({"direction":label,"part":index+1,"status":report.get("status","unknown"),
                                  "events_total":report.get("qualifying_events_total",0),
                                  "records_completed":report.get("records_completed",0),
                                  "events_completed":completed_event_count(report,direction),
                                  "events_remaining":max(0, int(report.get("qualifying_events_total",0)) - completed_event_count(report,direction)),
                                  "coverage_file":str(coverage_path)})
            print("MOTOR3_SHARD_PROGRESS "+json.dumps(shard_results[-1],ensure_ascii=False),flush=True)

    # Rebuild a single, auditable view from the 20 isolated shard directories.
    coverage={}
    event_rows={"up":[],"down":[]}
    event_totals={"up":0,"down":0}
    eligible_totals={"up":0,"down":0}
    completed_totals={"up":0,"down":0}
    skipped_totals={"up":0,"down":0}
    for label in ("pump","dump"):
        reset_merged_directory(BASE/label)
    for direction,label in (("up","pump"),("down","dump")):
        target_dir=BASE/label
        for index in range(10):
            shard=BASE/"shards"/label/f"part_{index+1:02d}"
            report_path=shard/"coverage.json"
            if report_path.is_file():
                report=json.loads(report_path.read_text(encoding="utf-8"))
                event_totals[direction]+=int(report.get("qualifying_events_total",0))
                eligible_totals[direction]+=int(report.get("events_with_valid_two_snapshot_windows",0))
                completed_totals[direction]+=completed_event_count(report,direction)
                skipped_totals[direction]+=int(report.get("events_skipped_after_5_attempts",0))
                for event_id,item in report.get("coverage",{}).items():
                    if event_id in coverage:
                        raise RuntimeError(f"Duplicate event checkpoint key across shards: {event_id}")
                    coverage[event_id]={**item,"motor3_shard":f"{label}/part_{index+1:02d}"}
            for path in (shard/label).glob("*.csv") if (shard/label).is_dir() else []:
                with path.open(newline="",encoding="utf-8") as handle:
                    rows=list(csv.DictReader(handle))
                event_id=str(rows[0].get("event_id","")) if rows else ""
                item=report.get("coverage",{}).get(event_id,{})
                # Never let stale files or failed/incomplete checkpoints enter
                # the current cohort's merged records or indicator statistics.
                if (item.get("status")!="complete"
                    or not valid_checkpoint_rows(rows,event_id,direction)):
                    continue
                destination=target_dir/path.name
                shutil.copy2(path,destination)
                event_rows[direction].append(rows)

    def analyze(direction):
        selected=event_rows[direction]
        result=[]
        for name in NAMES:
            absolute=[]; relative=[]
            for rows in selected:
                before,after=number(rows[0].get(name)),number(rows[1].get(name))
                if before is not None and after is not None:
                    absolute.append(after-before)
                    pct=indicator_percent_change(name,before,after)
                    if pct is not None:
                        relative.append(pct)
            result.append({"direction":direction,"indicator":name,
                "events_total":event_totals[direction],
                "events_with_absolute_delta":len(absolute),
                "events_with_percent_delta":len(relative),
                "median_absolute_change":statistics.median(absolute) if absolute else None,
                "mean_absolute_change":statistics.mean(absolute) if absolute else None,
                "median_percent_change":statistics.median(relative) if relative else None,
                "mean_percent_change":statistics.mean(relative) if relative else None,
                "events_increased":sum(x>0 for x in absolute),
                "events_decreased":sum(x<0 for x in absolute),
                "events_unchanged":sum(x==0 for x in absolute)})
        return result

    pump_analysis=analyze("up")
    dump_analysis=analyze("down")
    for filename,rows in (("pump_indicator_analysis.csv",pump_analysis),
                          ("dump_indicator_analysis.csv",dump_analysis)):
        with (BASE/filename).open("w",newline="",encoding="utf-8") as handle:
            writer=csv.DictWriter(handle,fieldnames=list(rows[0]))
            writer.writeheader(); writer.writerows(rows)

    total=event_totals["up"]+event_totals["down"]
    completed=completed_totals["up"]+completed_totals["down"]
    records=2*sum(len(event_rows[d]) for d in ("up","down"))
    summary={"status":"complete" if not failures and completed==total and len(coverage)==total else "partial",
      "phase":"motor3_20_shards_merged",
      "qualifying_events_total":total,
      "pump_events_over_15pct":event_totals["up"],"dump_events_over_15pct":event_totals["down"],
      "events_with_valid_two_snapshot_windows":eligible_totals["up"]+eligible_totals["down"],
      "events_incomplete_at_discovery":total-(eligible_totals["up"]+eligible_totals["down"]),
      "pump_events_with_two_snapshots":completed_totals["up"],
      "dump_events_with_two_snapshots":completed_totals["down"],
      "events_with_two_snapshots_completed":completed,
      "snapshots_per_event":2,"indicator_count":10,"indicator_names":list(NAMES),
      "records_total":total*2,"records_completed":records,"records_remaining":max(0,total*2-records),
      "progress_percent":round(records/(total*2)*100,2) if total else 100.0,
      "events_skipped_after_5_attempts":skipped_totals["up"]+skipped_totals["down"],
      "motor3_shards_total":20,"motor3_shards_completed":20-len(failures),
      "motor3_shard_results":shard_results,"motor3_shard_failures":failures,
      "raw_trades_or_orders_persisted":False,
      "pump_analysis_rows":len(pump_analysis),"dump_analysis_rows":len(dump_analysis),
      "coverage":coverage}
    (BASE/"coverage.json").write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding="utf-8")

    # Shard workers do not publish independently: their parent owns the only
    # Git commit, avoiding rebase conflicts from the parent's restored checkpoints.
    publication = publish_merged_outputs()
    print("MOTOR3_PUBLISH "+json.dumps({"success":publication},ensure_ascii=False),flush=True)
    print("MOTOR3_FINAL "+json.dumps({k:v for k,v in summary.items() if k!="coverage"},ensure_ascii=False),flush=True)
    if not shard_collection_execution_complete(summary):
        raise SystemExit(1)

if __name__=="__main__":
    main()
