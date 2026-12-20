"""Read-only projections and local evidence lookup, usable while the department is stopped."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import re

from ..strategy_rsi import journal, methods
from . import store, review, planner


def panel():
    with store.connect() as db:
        s=store.control(db)
        counts=dict(db.execute("""SELECT COUNT(*) AS jobs,COUNT(finished) AS closed,
            COUNT(*) FILTER (WHERE j.status='passed') AS passed,
            COUNT(*) FILTER (WHERE j.status='rejected') AS rejected,
            COUNT(*) FILTER (WHERE j.status IN ('rejected','passed')) AS completed,
            coalesce(SUM(t.stage),0) AS designs,
            coalesce(SUM(COALESCE(json_extract(r.report,'$.validation'),json_array_length(CAST(t.doc AS TEXT),'$.validations'))),0) AS validated,
            COUNT(*) FILTER (WHERE COALESCE(json_extract(r.report,'$.opened'),
                 json_extract(CAST(t.doc AS TEXT),'$.opened') IS NOT NULL)) AS opened
            FROM cr_jobs j JOIN tasks t ON j.run=t.id LEFT JOIN cr_reviews r ON r.run=j.run""").fetchone())
        counts.update(queue=db.execute("SELECT COUNT(*) FROM cr_topics WHERE status='queued'").fetchone()[0],
                      attempts=db.execute("SELECT COUNT(*) FROM cr_trials").fetchone()[0],
                      reviews=db.execute("SELECT COUNT(*) FROM cr_reviews WHERE legacy=0").fetchone()[0],
                      legacy=db.execute("SELECT COUNT(*) FROM tasks WHERE state='completed' AND id NOT IN (SELECT run FROM cr_jobs)").fetchone()[0])
        last=db.execute("""SELECT t.id,t.phase,t.stage,t.state,t.limit_n,j.n,j.started,t.updated,p.plan,j.status
                       FROM cr_jobs j JOIN cr_topics p ON p.id=j.topic JOIN tasks t ON t.id=j.run
                       ORDER BY j.n DESC LIMIT 1""").fetchone()
        upcoming=planner.choose(db)
        feed=[dict(r) for r in db.execute("SELECT at,kind,note,run FROM cr_log ORDER BY seq DESC LIMIT 10")]
    return s,counts,dict(last) if last else None,upcoming,feed


def previous():
    with store.connect() as db:
        row=db.execute("""SELECT id,mode,created,goal,stage,result,
                json_array_length(CAST(doc AS TEXT),'$.validations') AS validated,
                json_extract(CAST(doc AS TEXT),'$.opened') AS opened
                FROM tasks WHERE state='completed' AND id NOT IN (SELECT run FROM cr_jobs)
                ORDER BY updated DESC,rowid DESC LIMIT 1""").fetchone()
    return dict(row) if row else None


def recent(limit=12):
    """Compact human audit only. No result of this query is used by the research planner."""
    with store.connect() as db:
        return [dict(r) for r in db.execute("""
            SELECT j.n, j.run, j.finished, j.status, t.lane, t.parent,
                   json_extract(t.plan,'$.question') title,
                   json_extract(j.assignment,'$.selection.source') source,
                   json_extract(r.report,'$.n') versions, json_extract(r.report,'$.validation') validated,
                   json_extract(r.report,'$.opened') opened, json_extract(r.report,'$.next[0]') followup,
                   json_extract(r.report,'$.common[0].issue') issue
            FROM cr_jobs j JOIN cr_topics t ON t.id=j.topic JOIN cr_reviews r ON r.run=j.run
            WHERE j.finished IS NOT NULL ORDER BY j.n DESC LIMIT ?""",(limit,))]


def history(legacy=False,limit=500,offset=0):
    with store.connect() as db:
        sql="""SELECT t.id,t.created,t.updated,t.state,t.mode,t.result,t.stage,t.phase,j.n,
                COALESCE(json_extract(p.plan,'$.question'),t.goal) AS title,p.lane
                FROM tasks t LEFT JOIN cr_jobs j ON t.id=j.run LEFT JOIN cr_topics p ON j.topic=p.id
                WHERE j.run IS """+("NULL" if legacy else "NOT NULL")+" ORDER BY t.rowid DESC LIMIT ? OFFSET ?"
        return [dict(r) for r in db.execute(sql,(limit,offset))]


def report_for(rid):
    with store.connect() as db:
        row=db.execute("SELECT report FROM cr_reviews WHERE run=?",(rid,)).fetchone()
    if row:
        return json.loads(row[0])
    doc=journal.load(rid)
    return review.examine(doc)[0] if doc["state"] in journal.TERMINAL else None


def event_log(rid):
    return [dict(time=datetime.fromisoformat(r["ts"]).astimezone(store.HK).strftime("%m-%d %H:%M:%S"),
                 phase=r["phase"],note=r["note"]) for r in journal.events(rid)]


def topics():
    with store.connect() as db:
        return [dict(dict(row),plan=json.loads(row["plan"])) for row in db.execute("""
            SELECT * FROM cr_topics ORDER BY CASE status WHEN 'queued' THEN 0 WHEN 'running' THEN 1
            WHEN 'shelved' THEN 2 ELSE 3 END,score DESC,id DESC LIMIT 300""")]


def _matching(question):
    rows=history()+history(True,100)
    if re.search(r"七天|一周|一週|7 天|7天|本週|過去一星期",question):
        rows=[r for r in rows if datetime.fromisoformat(r["updated"]).timestamp()>=store.now()-7*86400]
    if "纏" in question or "四小時" in question or "4小時" in question:
        rows=[r for r in rows if any(k in r["title"] for k in ("纏","四小時","4 小時","4小時"))]
    return rows


def answer(question):
    """No model or free-form SQL. Only return facts traceable to an actual local run or decision."""
    if any(k in question.lower() for k in ("融合","fusion","選股能力","重驗","重跑","選題進度","研究進步")):
        from ..fusion_research.console import question as fusion_answer
        return fusion_answer(question)
    if any(k in question for k in ("下一題","下一题","下一步研究","失敗原因","失敗歸因","失败原因","研究記憶","研究记忆","有沒有進步","有没有进步",
        "財務品質","相對排名","成本門檻","調倉起點","重新入場","自我改進","研究方法對照")):
        from ..fusion_research import lab_view
        try:
            response=lab_view.respond(question)
            if response:return response
        except lab_view.ERRORS:
            return '目前無法核對自主複盤的收據，未引用這批結果。',[]
    if any(x in question.lower() for x in ("論文","论文","期刊","數學","数学","公式","model rsi","模型庫")):
        from ..quant_science import catalog,papers,ledger
        with store.connect() as db:
            count=db.execute("SELECT COUNT(*) FROM cr_papers").fetchone()[0]
            models=ledger.records(db,limit=300)
            recent=db.execute("SELECT run FROM cr_jobs WHERE json_extract(assignment,'$.science') IS NOT NULL ORDER BY n DESC LIMIT 1").fetchone()
        text=(f"數學研究有 {len(catalog.DEFS)} 個原生輸出、{len(catalog.zoo())} 項外部因子目錄，"
              f"已建立 {count} 筆文獻索引。最近 {len(models)} 項登記中，{sum(r['state']=='observed' for r in models)} 項通過前瞻觀察。")
        if not recent:
            return text+"尚未執行含數學模型的長期研究。",[]
        doc=journal.load(recent[0])
        formulas=[a for a in doc["attempts"] if a.get("model")]
        result=" ".join(f"V{a['index']+1} {a['formula']} " + " ".join(a["dev_reasons"][:1]) for a in formulas[-2:])
        return text+" 最近一題已驗算 "+str(len(formulas))+" 條交易模型公式。"+result,[recent[0]]
    if any(x in question for x in ("下一","值得","課題","方向","為何先")) and not any(k in question for k in ("失敗","放棄")):
        next_item=panel()[3]
        if not next_item:
            return "目前沒有已登記的下一題。啟動後會讀取開發紀錄和可用行情再排隊。",[]
        t=next_item["plan"]
        return " ".join([next_item["why"],t["question"],t["why"],t["experiment"],t["falsifier"]]),[t["parent"]] if t.get("parent") else []
    if "方法" in question or "升級" in question:
        m=methods.registry()
        tests=sum(x["tests"] for x in m)
        promoted=[x for x in m if x["state"]=="active"]
        return (f"最近 {len(m)} 個方法登記中有 {tests} 次有效對照，{len(promoted)} 個處於啟用狀態。"
                "至少三項不重疊開發實驗，平均差異及改善比例達標，才可改變提案順序。"),[r["origin"] for r in m[:3]]
    rows=_matching(question)
    if not rows:
        return "沒有吻合的研究紀錄，不能判定原因。",[]
    if any(k in question for k in ("失敗","放棄","纏","四小時","原因","4小時")):
        counter=Counter()
        details=[]
        refs=[]
        for r in rows[:40]:
            body=report_for(r["id"])
            if not body:
                continue
            counter.update({grp["issue"]:len(grp["versions"]) for grp in body["common"]})
            if len(details)<3:
                refs.append(r["id"])
                details.append(f"［{r['id'][-8:]}］"+" ".join(body["refuted"][:1]+body["unknown"][:1]))
        text="、".join(f"{k} {v} 版" for k,v in counter.most_common(5))
        return ("常見開發問題包括"+text+"。" if text else "尚無已分類的失敗。")+" ".join(details),refs
    closed=[r for r in rows if r["state"]=="completed"]
    summary=(f"符合的 {len(rows)} 題中完成 {len(closed)} 題，保存 {sum(r['stage'] for r in rows)} 版，"
             f"通過 {sum(r['result']=='passed' for r in closed)} 題。包括關聯的單次研究。")
    return summary+"\n"+"\n".join("［"+r["id"][-8:]+"］"+r["title"][:100] for r in rows[:4]),[r["id"] for r in rows[:4]]
