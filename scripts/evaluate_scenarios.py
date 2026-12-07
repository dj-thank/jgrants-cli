#!/usr/bin/env python3
"""Opt-in, read-only use-case audit of the published CLI, not an eligibility oracle."""
import argparse
import hashlib
import json
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "eval/scenarios.json").read_text(encoding="utf-8"))
API = "https://api.jgrants-portal.go.jp/exp"
QUERY_CACHE = {}
DETAIL_CACHE = {}
REQUESTS = 0
REQUEST_BUDGET = 64


def reset_session():
    """Keep consecutive audits/version comparisons independent in one process."""
    global REQUESTS
    REQUESTS = 0
    QUERY_CACHE.clear()
    DETAIL_CACHE.clear()


def valid_success(args, value):
    """A successful process is not necessarily a valid CLI response."""
    if not isinstance(value, dict) or value.get("schema_version") != "1.0" or "error" in value:
        return False
    command = args[0]
    if command in {"search", "detail", "files"}:
        source = value.get("source")
        if not isinstance(source, dict) or not isinstance(source.get("api_url"), str) or not utc(source.get("retrieved_at")):
            return False
    if command == "search":
        subsidies = value.get("subsidies")
        returned, total = value.get("returned_count"), value.get("total_count")
        return (isinstance(subsidies, list)
                and all(isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] for row in subsidies)
                and type(returned) is int and type(total) is int
                and returned == len(subsidies) and total >= returned
                and type(value.get("limited")) is bool and value["limited"] == (returned < total))
    if command == "detail":
        subsidy = value.get("subsidy")
        return isinstance(subsidy, dict) and subsidy.get("id") == args[1] and isinstance(value.get("attachments"), list)
    if command == "files":
        files = value.get("files")
        return (value.get("subsidy_id") == args[1] and isinstance(files, list)
                and type(value.get("file_count")) is int and value["file_count"] == len(files)
                and all(isinstance(item, dict) and isinstance(item.get("path"), str)
                        and isinstance(item.get("sha256"), str) and type(item.get("size_bytes")) is int for item in files))
    if command == "read":
        return isinstance(value.get("content"), str) and isinstance(value.get("path"), str)
    if command == "doctor":
        return type(value.get("ready")) is bool
    return False


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON key")
        obj[key] = value
    return obj


def reject_constant(_):
    raise ValueError("Non-finite JSON number")

def utc(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo else None
    except (AttributeError, ValueError):
        return None

def run(binary, args, *, live=False, env=None):
    global REQUESTS
    if live:
        # One process, sequential requests, at most 2.5 starts/sec; no retries.
        if REQUESTS >= REQUEST_BUDGET:
            raise RuntimeError("live request budget exhausted")
        REQUESTS += 1
        time.sleep(0.4)
    command = [binary, "--base-url", API, "--timeout", "10", "--retries", "0", *args]
    t = time.monotonic()
    try:
        p = subprocess.run(command, capture_output=True, timeout=75, env=env)
        elapsed = round(1000 * (time.monotonic() - t))
        try:
            obj = json.loads(p.stdout if p.returncode == 0 else p.stderr,
                             object_pairs_hook=unique_object, parse_constant=reject_constant)
        except (ValueError, UnicodeError):
            return {"exit": -1, "process_exit": p.returncode, "elapsed_ms": elapsed,
                    "data": {}, "error": "INVALID_CLI_JSON"}
        if p.returncode == 0:
            valid = valid_success(args, obj)
            code = None if valid else "INVALID_CLI_RESPONSE"
        else:
            error = obj.get("error") if isinstance(obj, dict) else None
            valid = isinstance(error, dict) and isinstance(error.get("code"), str) and bool(error["code"])
            code = error["code"] if valid else "INVALID_CLI_RESPONSE"
        return {"exit": p.returncode if valid else -1, "process_exit": p.returncode,
                "elapsed_ms": elapsed, "data": obj if valid else {}, "error": code}
    except subprocess.TimeoutExpired:
        return {"exit": -1, "error": "PROCESS_TIMEOUT", "data": {}}
    except OSError:
        return {"exit": -1, "error": "PROCESS_START_ERROR", "data": {}}

def search(binary, keyword, area=None, industry=None, employees=None, purpose=None, acceptance=1):
    args = ["search", "--keyword", keyword, "--acceptance", str(acceptance), "--json"]
    for flag, value in [("--area",area),("--industry",industry),("--employees",employees),("--purpose",purpose)]:
        if value is not None:
            args += [flag,value]
    key = (str(binary), *args)
    if key not in QUERY_CACHE:
        result = run(binary,args,live=True)
        result["arguments"] = args
        QUERY_CACHE[key] = result
    return QUERY_CACHE[key]

def rows(result):
    data = result["data"]
    if result["exit"] != 0 or not isinstance(data,dict):
        return []
    return data.get("subsidies", [])


def detail(binary, subsidy_id):
    key = (str(binary), subsidy_id)
    if key not in DETAIL_CACHE:
        DETAIL_CACHE[key] = run(binary, ["detail", subsidy_id, "--json"], live=True)
    return DETAIL_CACHE[key]


def execution_status(cases):
    """Report collector failure separately from unavailable document evidence."""
    if any(case.get("status") in {"fail", "retrieval_error", "unexpected_or_unavailable"}
           or (case.get("v2_evidence") and case["v2_evidence"].get("exit") != 0)
           for case in cases):
        return "failed"
    if any(case.get("status") == "unavailable_or_partial" for case in cases):
        return "partial"
    return "complete"

def summary(result):
    data = result["data"]
    return {"exit": result["exit"], "error": result["error"], "count": len(rows(result)),
            "source": data.get("source"), "conditions": data.get("search_conditions"),
            "metadata_count": data.get("metadata",{}).get("resultset",{}).get("count"),
            "elapsed_ms": result.get("elapsed_ms"),"arguments": result["arguments"]}

def explicit_area(row, area):
    value = row.get("target_area_search")
    return isinstance(value,str) and (area in [x.strip() for x in value.split("/")] or
                                      "全国" in [x.strip() for x in value.split("/")])

def title_match(row, terms):
    title = str(row.get("title") or "").casefold()
    return any(term.casefold() in title for term in terms)

def relevant(row, area, terms):
    return bool(row.get("id") and row.get("computed_acceptance_status") == "open" and
                explicit_area(row, area) and title_match(row, terms))

def candidate(row):
    return {key:row.get(key) for key in ("id","title","target_area_search","target_number_of_employees",
        "acceptance_start_datetime","acceptance_end_datetime","computed_acceptance_status","subsidy_max_limit","institution_name")}

def collect(results, area, terms):
    merged={}
    for result in results:
        for row in rows(result):
            if relevant(row,area,terms):
                merged.setdefault(row["id"],candidate(row))
    return merged

def sort_key(row):
    return (utc(row.get("acceptance_end_datetime")) or datetime.max.replace(tzinfo=timezone.utc),
            row["id"])

def audit(binary, out):
    reset_session()
    results=[]
    selected={}
    for id_,prompt,keyword,area,industry,employees,purpose,alternative,terms in CASES:
        baseline=search(binary,keyword,area,industry,employees,purpose)
        # Compare a strict filter plan with explicit wider retrieval; qualification stays unchanged.
        broad=search(binary,keyword,area)
        alternate=search(binary,alternative,"全国" if area=="全国" else None)
        phases=[baseline,broad,alternate]
        old=collect([baseline],area,terms)
        new=collect(phases,area,terms)
        extra=[v for k,v in new.items() if k not in old]
        ranked=sorted(new.values(),key=sort_key)
        if ranked:
            selected[id_]=ranked[0]
        ends=[utc(x.get("acceptance_end_datetime")) for x in rows(broad)]
        valid=[x for x in ends if x is not None]
        inversions=sum(a>b for a,b in zip(valid,valid[1:]))
        item={"id":id_,"scenario":prompt,"requests":[summary(x) for x in phases],
              "baseline_proxy":len(old),"expanded_proxy":len(new),"added_proxy":len(extra),
              "baseline_examples":sorted(old.values(),key=sort_key)[:3],
              "added_examples":sorted(extra,key=sort_key)[:3],"expanded_examples":ranked[:3],
              "deadline_order_inversions":inversions,
              "status":"retrieval_error" if any(x["exit"]!=0 for x in phases) else
                      "candidate_found" if new else "no_proxy_match",
              "criterion":"Explicit target prefecture or nationwide + open dates + title keyword; not eligibility"}
        results.append(item)
        print("CASE "+json.dumps(item,ensure_ascii=False,separators=(",",":")),flush=True)
    # Control 17: intentional unlikely keyword. Zero is not guaranteed by the API.
    zero=search(binary,"存在しない補助金検証語ZXQ918273645")
    item={"id":"17","scenario":"存在しない検索語を正常0件と区別","requests":[summary(zero)],
          "status":"pass" if zero["exit"]==0 and not rows(zero) else "unexpected_or_unavailable"}
    results.append(item)
    print("CASE "+json.dumps(item,ensure_ascii=False),flush=True)
    # Control 18: invalid argument must fail before network.
    bad=run(binary,["search","--keyword","a","--json"])
    item={"id":"18","scenario":"不正な1文字の検索語","exit":bad["exit"],"error":bad["error"],
          "status":"pass" if bad["exit"]==2 and bad["error"]=="INVALID_ARGUMENT" else "fail"}
    results.append(item)
    print("CASE "+json.dumps(item,ensure_ascii=False),flush=True)
    # Control 19: historical retrieval and no inference of eligibility.
    history=search(binary,"事業承継","全国",acceptance=0)
    counts={}
    for row in rows(history):
        status=row.get("computed_acceptance_status")
        counts[str(status)]=counts.get(str(status),0)+1
    item={"id":"19","scenario":"終了済み募集を含む履歴調査","requests":[summary(history)],
          "computed_status_counts":counts,"status":"pass" if history["exit"]==0 else "unavailable"}
    results.append(item)
    print("CASE "+json.dumps(item,ensure_ascii=False),flush=True)
    # Control 20: same-response detail/files, byte integrity, real document read.
    # Try at most three selected candidate IDs; never infer document eligibility from title.
    attempts=[]
    with tempfile.TemporaryDirectory(prefix="jgrants-eval-") as temp:
        doctor=run(binary,["doctor","--format","pdf","--json"])
        tried=set()
        for id_ in ["01","02","13","15","11","03","04","05","06","07","08","09","10","12","14","16"]:
            pick=selected.get(id_)
            if not pick or pick["id"] in tried or len(attempts)>=3:
                continue
            tried.add(pick["id"])
            f=run(binary,["files",pick["id"],"--include-detail","--output",temp,"--json"],live=True)
            data=f["data"]
            saved=[]
            for file in data.get("files",[]):
                p=Path(file["path"])
                payload=p.read_bytes()
                check=hashlib.sha256(payload).hexdigest()==file.get("sha256") and len(payload)==file.get("size_bytes",len(payload))
                saved.append({"name":p.name,"bytes":len(payload),"hash_ok":check})
            docs=[x for x in data.get("files",[]) if Path(x["path"]).suffix.lower() in {".pdf",".docx",".xlsx",".pptx"}]
            extracted=[]
            # Prefer one PDF and one Office document if available.
            for kind in ("pdf","office"):
                doc=next((x for x in docs if (Path(x["path"]).suffix.lower()==".pdf")==(kind=="pdf")),None)
                if doc:
                    read=run(binary,["read","--json","--",doc["path"]])
                    content=read["data"].get("content","")
                    extracted.append({"kind":kind,"name":Path(doc["path"]).name,"exit":read["exit"],
                                      "error":read["error"],"chars":len(content),
                                      "excerpt":" ".join(content.split())[:220]})
            sub=data.get("subsidy",{})
            attempt={"scenario_id":id_,"id":pick["id"],"title":sub.get("title"),"exit":f["exit"],"error":f["error"],
                     "source":data.get("source"),"official_url":sub.get("front_subsidy_detail_page_url"),
                     "workflows":[candidate(w) | {"round":w.get("fiscal_year_round")} for w in (sub.get("workflow") or [])],
                     "files":saved,"extracted":extracted}
            attempts.append(attempt)
            if saved and all(x["hash_ok"] for x in saved) and any(x["chars"]>0 for x in extracted):
                break
        item={"id":"20","scenario":"候補のv2詳細・添付保存・SHA-256・公募資料読取","doctor_exit":doctor["exit"],
              "doctor_ready":doctor["data"].get("ready"),"attempts":attempts,
              "status":"pass" if any(a["files"] and all(f["hash_ok"] for f in a["files"]) and
                               any(d["chars"]>0 for d in a["extracted"]) for a in attempts) else "unavailable_or_partial"}
        results.append(item)
        print("CASE "+json.dumps(item,ensure_ascii=False),flush=True)
    aggregate={"scenario_count":len(results),"live_cli_calls":REQUESTS,
               "baseline_proxy_cases":sum(x.get("baseline_proxy",0)>0 for x in results),
               "expanded_proxy_cases":sum(x.get("expanded_proxy",0)>0 for x in results),
               "cases_with_added_proxy":sum(x.get("added_proxy",0)>0 for x in results),
               "deadline_inversion_cases":sum(x.get("deadline_order_inversions",0)>0 for x in results),
               "retrieval_error_cases":sum(x["status"]=="retrieval_error" for x in results)}
    report={"started_with_cli":subprocess.check_output([binary,"--version"],text=True).strip(),
            "finished_at":datetime.now(timezone.utc).isoformat(),"aggregate":aggregate,"cases":results,
            "execution_status":execution_status(results),
            "scope":"Retrieval experiment only; complete does not mean suitable grants or verified eligibility."}
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("SUMMARY "+json.dumps(aggregate,ensure_ascii=False),flush=True)
    return 1 if report["execution_status"] == "failed" else 0

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary",required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--live",action="store_true",required=True,help="Explicitly authorize public API read-only calls")
    args=parser.parse_args()
    raise SystemExit(audit(args.binary,args.output))
