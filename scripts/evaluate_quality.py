#!/usr/bin/env python3
"""Second-pass evaluation: explicit topic/stage screening and v2 evidence, no eligibility verdict."""
import argparse
import hashlib
import html
import json
import re
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from scripts import evaluate_scenarios as base

RULES = json.loads((base.ROOT / "eval/quality-rules.json").read_text(encoding="utf-8"))
POST_AWARD = ["事業化状況報告","事業完了後申請","実績報告","採択者専用","交付決定者専用"]
COMMISSION = ["（委託）","(委託)","委託業務","調査分析業務"]
MUNICIPAL = re.compile(r"【([^】]*(?:市|町|村|区))】")

def normalize(text):
    return unicodedata.normalize("NFKC", str(text or "")).casefold()

def contains(text, term):
    return normalize(term) in normalize(text)

def classify_title(row, rule):
    title = row.get("title") or ""
    if row.get("computed_acceptance_status") != "open":
        return "not_open", ["一覧の日時状態がopenではない"]
    matched = [x for x in POST_AWARD if contains(title,x)]
    if matched:
        return "stage_mismatch", matched
    matched = [x for x in rule["exclude"] if contains(title,x)]
    if matched:
        return "explicit_mismatch", matched
    matched = [x for x in COMMISSION if contains(title,x)]
    if matched:
        return "funding_type_review", matched
    matched = [x for x in rule["strong"] if contains(title,x)]
    if not matched:
        return "topic_unconfirmed", []
    if MUNICIPAL.search(title):
        return "municipality_conditional", matched
    return "review_candidate", matched

def screen(results, area, rule):
    unique={}
    for result in results:
        for row in base.rows(result):
            if row.get("id") and base.explicit_area(row,area):
                unique.setdefault(row["id"],row)
    return [base.candidate(row) | {"triage":classify_title(row,rule)[0],
                                   "signals":classify_title(row,rule)[1]}
            for row in unique.values()]

def rank(row):
    return (row["triage"]!="review_candidate", -len(row["signals"]), *base.sort_key(row))

def eligible_for_review(rows):
    return sorted([r for r in rows if r["triage"] in {"review_candidate","municipality_conditional"}],
                  key=rank)

def plain(value):
    return " ".join(html.unescape(re.sub(r"<[^>]*>"," ",str(value or ""))).split())

def examine(binary, row, area, industry):
    detail=base.detail(binary,row["id"])
    data=detail["data"]
    sub=data.get("subsidy",{})
    workflows=sub.get("workflow") or []
    rounds=[{"id":w.get("id"),"round":w.get("fiscal_year_round"),"area":w.get("target_area_search"),
             "area_detail":w.get("target_area_detail"),"start":w.get("acceptance_start_datetime"),
             "end":w.get("acceptance_end_datetime"),"status":w.get("computed_acceptance_status")}
            for w in workflows]
    matching=[w for w in workflows if base.explicit_area(w,area) and w.get("computed_acceptance_status")=="open"]
    if detail["exit"]!=0:
        decision="detail_unavailable"
    elif not matching:
        decision="round_or_area_unconfirmed"
    elif industry and sub.get("industry") and industry not in str(sub["industry"]):
        decision="industry_needs_review"
    elif row["triage"]=="municipality_conditional":
        decision="municipality_conditional"
    else:
        decision="detail_reviewed_not_eligibility"
    return {"id":row["id"],"title":sub.get("title",row["title"]),"decision":decision,
            "exit":detail["exit"],"error":detail["error"],"source":data.get("source"),
            "official_url":sub.get("front_subsidy_detail_page_url"),"industry":sub.get("industry"),
            "purpose":sub.get("use_purpose"),"employees":sub.get("target_number_of_employees"),
            "rate":sub.get("subsidy_rate"),"max_limit":sub.get("subsidy_max_limit"),
            "description":plain(sub.get("detail")),
            "description_excerpt":plain(sub.get("detail"))[:650],
            "description_excerpt_truncated":len(plain(sub.get("detail")))>650,"workflows":rounds,
            "matching_open_rounds":len(matching),"attachment_count":len(data.get("attachments",[]))}

def emit(item):
    print("QUALITY_CASE "+json.dumps(item,ensure_ascii=False,separators=(",",":")),flush=True)

def audit(binary,out):
    base.reset_session()
    base.REQUEST_BUDGET=80
    cases=[]
    picks=[]
    for id_,prompt,keyword,area,industry,employees,purpose,alternative,_ in base.CASES:
        rule=RULES[id_]
        first=base.search(binary,keyword,area,industry,employees,purpose)
        queries=[first,base.search(binary,keyword,"全国"),
                 base.search(binary,rule["alt"],None if area!="全国" else "全国")]
        screened=screen(queries,area,rule)
        if not eligible_for_review(screened) and area!="全国":
            queries.append(base.search(binary,alternative,area))
            screened=screen(queries,area,rule)
        initial=eligible_for_review(screen([first],area,rule))
        retained=eligible_for_review(screened)
        counts={}
        for r in screened:
            counts[r["triage"]]=counts.get(r["triage"],0)+1
        evidence=None
        if retained and base.REQUESTS<75:
            evidence=examine(binary,retained[0],area,industry)
            if evidence["exit"]==0 and evidence["matching_open_rounds"]>0:
                picks.append((id_,retained[0],evidence))
        excluded=[r for r in screened if r["triage"] in {"stage_mismatch","explicit_mismatch","funding_type_review"}]
        item={"id":id_,"scenario":prompt,"queries":[base.summary(x) for x in queries],
              "baseline_reviewable":len(initial),"expanded_reviewable":len(retained),
              "triage_counts":counts,"review_candidates":retained[:3],"flagged_examples":excluded[:4],
              "v2_evidence":evidence,"status":"retrieval_error" if any(x["exit"]!=0 for x in queries) else
                      "review_candidate" if retained else "no_review_candidate",
              "eligibility_confirmed":False}
        cases.append(item)
        emit(item)
    zero=base.search(binary,"存在しない補助金検証語ZXQ918273645")
    item={"id":"17","scenario":"検索0件","status":"pass" if zero["exit"]==0 and not base.rows(zero) else "fail",
          "query":base.summary(zero)}
    cases.append(item)
    emit(item)
    bad=base.run(binary,["search","--keyword","a","--json"])
    item={"id":"18","scenario":"不正な検索語","status":"pass" if bad["exit"]==2 and bad["error"]=="INVALID_ARGUMENT" else "fail",
          "exit":bad["exit"],"error":bad["error"]}
    cases.append(item)
    emit(item)
    history=base.search(binary,"事業承継","全国",acceptance=0)
    counts={}
    for row in base.rows(history):
        state=row.get("computed_acceptance_status")
        counts[str(state)]=counts.get(str(state),0)+1
    item={"id":"19","scenario":"履歴・受付状態","status":"pass" if history["exit"]==0 else "fail",
          "query":base.summary(history),"computed_status_counts":counts}
    cases.append(item)
    emit(item)
    attempts=[]
    with tempfile.TemporaryDirectory(prefix="jgrants-quality-") as output:
        doctor=base.run(binary,["doctor","--format","pdf","--json"])
        # Prefer a shortlisted candidate with a known relevant open round; no automatic grant recommendation.
        for id_,row,evidence in sorted(picks,key=lambda x:(x[0] not in {"01","02","04","13","16"},x[0])):
            if len(attempts)>=3 or base.REQUESTS>=80:
                break
            if not evidence["attachment_count"]:
                continue
            saved=base.run(binary,["files",row["id"],"--include-detail","--output",output,"--json"],live=True)
            data=saved["data"]
            files=[]
            extractions=[]
            for f in data.get("files",[]):
                path=Path(f["path"])
                payload=path.read_bytes()
                files.append({"name":path.name,"kind":f.get("kind"),"bytes":len(payload),
                              "hash_ok":hashlib.sha256(payload).hexdigest()==f.get("sha256") and len(payload)==f.get("size_bytes")})
            documents=sorted([f for f in data.get("files",[]) if Path(f["path"]).suffix.lower() in {".pdf",".docx",".xlsx",".pptx"}],
                             key=lambda f:(f.get("kind")!="application_guidelines",Path(f["path"]).suffix.lower()!=".pdf"))
            if documents:
                f=documents[0]
                read=base.run(binary,["read","--json","--",f["path"]])
                content=read["data"].get("content","")
                extractions.append({"name":Path(f["path"]).name,"exit":read["exit"],"error":read["error"],
                                    "chars":len(content),"excerpt":plain(content)[:320]})
            attempts.append({"scenario_id":id_,"id":row["id"],"title":row["title"],"exit":saved["exit"],
                             "error":saved["error"],"source":data.get("source"),"files":files,"extracted":extractions})
            if files and all(x["hash_ok"] for x in files) and any(x["chars"]>0 for x in extractions):
                break
        item={"id":"20","scenario":"選別後の候補から公募要領を取得・読取","doctor_ready":doctor["data"].get("ready"),
              "attempts":attempts,"status":"pass" if any(a["files"] and all(f["hash_ok"] for f in a["files"]) and
                       any(d["chars"]>0 for d in a["extracted"]) for a in attempts) else "unavailable_or_partial"}
        cases.append(item)
        emit(item)
    aggregate={"scenario_count":len(cases),"live_cli_calls":base.REQUESTS,
        "baseline_reviewable_cases":sum(c.get("baseline_reviewable",0)>0 for c in cases),
        "expanded_reviewable_cases":sum(c.get("expanded_reviewable",0)>0 for c in cases),
        "cases_with_more_reviewable":sum(c.get("expanded_reviewable",0)>c.get("baseline_reviewable",0) for c in cases),
        "cases_with_flagged_candidates":sum(bool(c.get("flagged_examples")) for c in cases),
        "v2_details_success":sum(bool(c.get("v2_evidence") and c["v2_evidence"]["exit"]==0) for c in cases),
        "v2_matching_open_round":sum(bool(c.get("v2_evidence") and c["v2_evidence"]["matching_open_rounds"]) for c in cases),
        "retrieval_error_cases":sum(c["status"]=="retrieval_error" for c in cases),
        "eligibility_confirmed_cases":0}
    report={"finished_at":datetime.now(timezone.utc).isoformat(),"aggregate":aggregate,"cases":cases,
            "execution_status":base.execution_status(cases),
            "scope":"Deterministic scenario-specific review rubric, not an autonomous LLM benchmark; no eligibility claims."}
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("QUALITY_SUMMARY "+json.dumps(aggregate,ensure_ascii=False),flush=True)
    return 1 if report["execution_status"] == "failed" else 0

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary",required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--live",action="store_true",required=True)
    args=parser.parse_args()
    raise SystemExit(audit(args.binary,args.output))
