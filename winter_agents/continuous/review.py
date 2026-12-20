"""Two deliberately different projections. Never give a strategy author the audit report."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
from ..strategy_rsi import critique, journal, methods, mine
from . import store
from . import evidence_quality

LABELS = {**critique.TITLES,"invalid":"程式未通過檢查","duplicate":"邏輯或交易重複","empty":"沒有可評估版本"}
ACTIONS = {
    "sparse":"擴大事先選定的股票池，分開比較事件本身與附加確認。",
    "silent":"移除一個交集條件，用同一時段量度訊號流失。",
    "timing":"比較同棒確認與等待下一次確認的差異。",
    "cost":"固定進場事件，改用較少換手的退出；若淨值仍低於對照就放棄改動。",
    "drawdown":"對照波動過濾與不過濾的風險差異。",
    "unstable":"分開上升、下跌與橫行環境，尋找表現反轉的條件。",
    "missing":"優先核對第二來源與遲一棒成交結果，再解讀訊號。",
    "stop":"比較立即進場和先等價格重新站穩的出場分布。",
    "late":"比較趨勢逆轉退出和定時退出。",
    "negative":"挑戰原本的方向，測試相反條件是否也無法覆蓋成本。",
    "concentration":"換未參與開發的股票，檢驗是否只靠少數標的。",
    "crowded":"固定資金與持倉上限，用較少重疊的入場條件比較錯失交易。",
    "benchmark":"在相同股票與時段比較等權持有，檢查能否提供額外回報。",
    "invalid":"隔離檢查程式欄位、時序與輸出後，再判斷理論。",
    "duplicate":"排除只改常數、改名和產生相同訊號的版本。",
}
FIRST = ("missing","cost","sparse","silent","unstable","concentration","drawdown","stop","late","negative",
         "crowded","benchmark","timing","invalid","duplicate")


def lessons(attempts):
    """Only enums, structure hashes and development metrics. No captions or user-supplied prose."""
    issues, shapes, fields, evidence, methods_used = Counter(), [], Counter(), [], Counter()
    patterns=[]
    for item in attempts:
        m=item.get("train") or {}
        pattern=item.get("diagnosis",{}).get("adverse_pattern")
        if m and pattern and not item.get("duplicate"):
            name,op,_=pattern["condition"]
            if name in mine.TERMS and op in (">","<") and pattern["blocks"]>=2 and pattern["count"]>=15:
                # A discovered split is exploratory. Only transfer its direction, never its fitted threshold.
                patterns.append(dict(field=name,direction="high" if op==">" else "low",version=item["index"]+1,
                      observations=pattern["count"],blocks=pattern["blocks"],tested=pattern["tested"],
                      flagged=pattern["flagged_bps"],other=pattern["other_bps"]))
        codes={x["code"] for x in item.get("diagnosis",{}).get("issues",[]) if x["code"] in LABELS}
        if item.get("outcome") in ("invalid","duplicate"):
            codes.add(item["outcome"])
        issues.update(sorted(codes))
        if item.get("shape") and item.get("outcome") in ("disproved","duplicate"):
            shapes.append(item["shape"])
        fields.update(item.get("fields",[]))
        name = item.get("method")
        if name in methods.ALLOWED:
            methods_used[name]+=1
        if m:
            evidence.append(dict(version=item["index"]+1, trades=m["trades"], net=m["return_pct"],
                                 cost=m["cost_pct"], blocks=m["positive_blocks"],
                                 missing=m.get("missing_held",0), issues=sorted(codes)))
    focus = max((x for x in FIRST if x in issues),key=lambda x:issues[x],default="challenge")
    return dict(issues=dict(issues.most_common()),fields=dict(fields.most_common(12)),focus=focus,
                development=evidence_quality.direction(attempts),
                designs=len(attempts),tested=len(evidence),avoid=shapes,methods=dict(methods_used),
                positive=sum(e["net"]>0 for e in evidence), evidence=evidence,
                patterns=sorted(patterns,key=lambda x:(-x["blocks"],-x["observations"],x["version"]))[:6],
                next=ACTIONS.get(focus,"用另一組觀測條件尋找相反證據。"))


def examine(doc):
    """Human audit can report validation weaknesses without disclosing them to the planner."""
    attempts=doc["attempts"]
    public=lessons(attempts)
    grouped=defaultdict(list)
    observations, unknown, refuted, technical, controls = [], [], [], [], []
    for a in attempts:
        tag=f"V{a['index']+1}"
        for x in a.get("diagnosis",{}).get("issues",[]):
            grouped[x["code"]].append(tag)
        if a.get("outcome")=="invalid":
            technical.append(tag+" 程式未完成有效回測。"+a.get("error","")[:160])
        if a.get("outcome")=="disproved":
            refuted.append(tag+" 在開發樣本遭反駁。"+a.get("falsifier","")[:180])
        m=a.get("train",{})
        if m.get("missing_held"):
            technical.append(f"{tag} 持倉期間有 {m['missing_held']} 個缺報價觀測。")
        if m and m["trades"]<24:
            unknown.append(f"{tag} 只成交 {m['trades']} 筆，無法把樣本不足當成理論失效。")
        if m and m["gross_pct"]>0>=m["return_pct"]:
            observations.append(f"{tag} 開發期毛回報 {m['gross_pct']:+.2f}%，扣成本 {m['return_pct']:+.2f}%。")
        if a.get("experiment"):
            controls.append(dict(version=tag,**a["experiment"]))
    for v in doc.get("validations",[]):
        i=v["index"]
        tag=f"V{i+1}"
        if "error" in v:
            technical.append(tag+" 驗證失敗。"+v["error"])
            continue
        tr=attempts[i]["train"]["return_pct"]
        net,stress=v["metrics"]["return_pct"],v["stress"]["return_pct"]
        observations.append(f"{tag} 開發 {tr:+.2f}%，驗證 {net:+.2f}%，雙倍成本 {stress:+.2f}%。")
        if net>0>=stress:
            refuted.append(f"{tag} 在該驗證期無法承受雙倍成本。")
        if tr>net:
            unknown.append(tag+" 跨期表現下降，未能區分市場狀態改變與過度擬合。")
    if any(a.get("duplicate") for a in attempts):
        technical.append("存在經濟行為相同的版本，已排除重複入選。")
    if not attempts or doc.get("state") in ("failed","expired","blocked","cancelled"):
        technical.extend((doc.get("decision") or {}).get("reasons",[])[:2])
    if not doc.get("opened"):
        unknown.append("未啟用本題最終樣本，沒有最終有效性結論。")
    else:
        unknown.append("最終樣本已用盡，後續研究不能重開或據此調整策略。")
    if public["patterns"]:
        p=public["patterns"][0]
        observations.append(f"V{p['version']} 的虧損分組中，{mine.TERMS[p['field']]}"+
             ("偏高" if p["direction"]=="high" else "偏低")+
             f"的 {p['observations']} 筆平均 {p['flagged']:+.1f} 基點，其餘 {p['other']:+.1f} 基點。")
        unknown.append(f"分組是在開發資料試過 {p['tested']} 個切分後挑出的線索。它可能來自巧合，需用不同股票或時段再驗。")
    if not refuted:
        refuted.append("現有證據不足以否定整個方向。")
    if not technical:
        technical.append("本輪檢查未記錄程式或資料異常，回測器仍可能存在未檢出的偏差。")
    common = [dict(issue=LABELS.get(code,code),versions=versions)
              for code,versions in sorted(grouped.items(),key=lambda row:-len(row[1]))]
    alternatives = [ACTIONS[x] for x in public["issues"] if x in ACTIONS][:3]
    report=dict(question=doc["plan"]["goal"],observations=observations,common=common,
                technical=technical,refuted=refuted,unknown=unknown,next=alternatives or [public["next"]],
                controlled=controls,method=doc.get("method_report",{}).get("registry",{}),
                status=(doc.get("decision") or {}).get("status",doc["state"]),
                n=len(attempts),validation=len(doc.get("validations",[])),opened=bool(doc.get("opened")))
    if (doc.get("validations") or doc.get("opened")) and report.get("status") in ("rejected","failed","disproved"):
        report["audit_route"]="independent_failure"
    return report,public


def import_history():
    with store.connect() as db:
        ids = [r[0] for r in db.execute("""SELECT id FROM tasks WHERE state='completed'
                AND id NOT IN (SELECT run FROM cr_reviews) AND id NOT IN (SELECT run FROM cr_jobs)
                ORDER BY rowid DESC LIMIT 100""")]
    for rid in ids:
        doc=journal.load(rid)
        report,public=examine(doc)
        when=int(datetime.fromisoformat(doc.get("updated",doc["created"])).timestamp())
        with store.connect(True) as db:
            db.execute("INSERT OR IGNORE INTO cr_reviews VALUES(?,?,?,?,1)",
                       (rid,when,store.encode(report),store.encode(public)))
    return len(ids)


def memory(db,limit=40):
    # Intentionally unable to inspect the validation report, decision, holdout or original files.
    return [dict(run=rid,**json.loads(v)) for rid,v in db.execute(
        "SELECT run,lessons FROM cr_reviews WHERE legacy=0 OR run IN (SELECT id FROM tasks WHERE mode='C') "
        "ORDER BY at DESC,rowid DESC LIMIT ?",(limit,))]


def fusion_lesson(result):
    """Only typed development outcomes can cross from daily ML into future proposals."""
    from ..fusion_research import agenda
    return agenda.lesson(result)


def briefing(records):
    counts=Counter()
    for r in records:
        counts.update(r["issues"])
    return dict(studies=len(records),frequent=dict(counts.most_common(8)),
                recent=[{k:r[k] for k in ("focus","issues","tested","positive","next")}
                        for r in records[:5]])


def daily(at=None):
    at=store.now() if at is None else int(at)
    day=store.day(at)
    from . import funding
    fees=funding.summary(at)
    with store.connect(True) as db:
        start=int(datetime.fromisoformat(day).replace(tzinfo=store.HK).timestamp())
        recs=db.execute("""SELECT r.run,r.report,r.lessons,t.plan FROM cr_reviews r
                     JOIN cr_jobs j ON j.run=r.run JOIN cr_topics t ON t.id=j.topic
                     WHERE r.at>=? AND r.at<? ORDER BY r.at""",(start,start+86400)).fetchall()
        topics,issues=[],Counter()
        for rid,doc,summary,raw in recs:
            r=json.loads(doc)
            topics.append(dict(id=rid,title=json.loads(raw)["question"],attempts=r["n"],
                               validations=r["validation"],status=r["status"],next=r["next"][0]))
            issues.update(json.loads(summary)["issues"])
        s=store.control(db)
        result=dict(day=day,completed=sum(t["status"] in ("passed","rejected") for t in topics),
                    attempts=sum(t["attempts"] for t in topics),passed=sum(t["status"]=="passed" for t in topics),
                    activity=topics,issues={LABELS.get(k,k):v for k,v in issues.most_common(6)},
                    fees=fees,phase=s["phase"],current=s["current"],
                    trials=db.execute("SELECT COUNT(*) FROM cr_trials WHERE at>=? AND at<?",(start,start+86400)).fetchone()[0])
        db.execute("INSERT OR REPLACE INTO cr_reports VALUES(?,?,?)",(day,at,store.encode(result)))
    return result
