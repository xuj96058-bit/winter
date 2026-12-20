"""Plan experiments from development-only evidence, challenges, new observables and approved reading."""
from __future__ import annotations

from collections import Counter
import json
import re

from ..strategy_rsi import mandate, mine
from . import review, store

LANES = {"deepen":"深入已有方向","challenge":"尋找反例","explore":"探索新理論"}
MIX = {"deepen":.5,"challenge":.3,"explore":.2}
WEIGHTS = {"cause":.25,"information":.25,"data":.20,"novelty":.15,"feasible":.10,"mission":.05}
METRICS = {"cause":"能否解釋失敗","information":"新增資訊","data":"資料供應","novelty":"差異","feasible":"成本可行性","mission":"使命"}
FEATURES={**mine.TERMS,"h4_buy3":"四小時纏論三買","d1_breakout":"日線中樞突破","d1_ret":"日線報酬",
          "h4_ret":"四小時報酬","trend":"偏離均線","rel_volume":"相對成交量"}
SPECIAL={"h4_buy3","d1_breakout"}
CONTEXTS=("daily_return","volume_shock","vol12","pressure","trend","gap","range_pct","position")
IDEAS={
    "sparse":("h4_buy3","d1_breakout","range_break"),"silent":("range_break","h4_ret","gap"),
    "cost":("d1_ret","h4_ret","trend"),"unstable":("range_break","d1_breakout","stretch"),
    "missing":("d1_ret","intraday","daily_return"),"negative":("distance_vwap","gap","pressure"),
    "concentration":("volume_shock","trend","position"),"drawdown":("lower_wick","vol12","gap"),
    "stop":("range_break","low_break","distance_vwap"),"late":("upper_wick","h4_ret","roc24"),
}
NEEDS={"breadth":"擴大股票池","quality":"覆核成交品質","regime":"跨市況","persistence":"延長觀察期"}
FAMILIES = {
    "timing":"等待下一次確認能否減少過早進場",
    "hold":"降低退出頻率能否抵消交易成本",
    "regime":"加上市場狀態條件能否改善跨期一致性",
    "contrast":"反向條件會否推翻原來的解釋",
    "event":"後續價格變動能否覆蓋成本",
}
BIASES = {"timing":"等待價格確認可能減少假訊號，但也可能錯過主要變動。",
          "hold":"若優勢來自持續供需，延後退出應可降低換手成本。",
          "regime":"若變動只在特定狀態延續，分組後的差異應可跨時段重現。",
          "contrast":"若相反條件同樣有效，原訊號可能只捕捉了整體市場方向。",
          "event":"價格或成交量異常若反映持續需求，之後的走勢應優於同期對照。"}
TAGS = {"纏論":"h4_buy3","四小時":"h4_ret","4小時":"h4_ret","日線":"d1_ret","突破":"range_break",
        "均值":"stretch","跳空":"gap","成交量":"volume_shock","波動":"vol12","影線":"lower_wick",
        "逆勢":"low_break","趨勢":"trend","動能":"roc24","盤中":"intraday","壓力":"pressure",
        "反轉":"distance_vwap","收盤":"position","缺口":"gap","vwap":"distance_vwap"}


def _safe(value, limit=360):
    text = mandate._text(value, limit)
    if not text or re.search(r"https?://|!?\[.+\]\(|<[^>]+>|\\\\", text, re.I):
        raise ValueError("課題須為不含連結、指令附件或密鑰的短文。")
    return text


def approve(title, body):
    title,body = _safe(title,100),mandate._text(body,5000)
    if not body:
        raise ValueError("請提供獲准的研究摘要。")
    key = mandate.fingerprint([title,body])
    with store.connect(True) as db:
        db.execute("INSERT OR REPLACE INTO cr_notes VALUES(?,?,?,?,1)",(key,title,body,store.now()))
        store.log(db,"reading","已加入獲准的本機研究筆記。")
    return key


def readings(db):
    return [dict(r) for r in db.execute("SELECT * FROM cr_notes WHERE active=1 ORDER BY added DESC LIMIT 32")]


def _tags(text):
    return list(dict.fromkeys(v for k,v in TAGS.items() if k in text.lower()))


def signature(t):
    # New wording, new prices, new horizon numbers and different names do not create new mechanisms.
    family=t["family"]
    # An unused context and reversed order of a two-sided contrast must not buy extra trials.
    contextual=family in ("regime","event")
    return (t["anchor"],t["context"] if contextual else "",
            t["direction"] if family!="contrast" else "", "regime" if contextual else family,
            t["condition"] if contextual else "")


def similarity(x,y):
    a,b=signature(x),signature(y)
    return round(sum(w for u,v,w in zip(a,b,(.35,.2,.15,.2,.10)) if u==v),3)


def key(t):
    return mandate.fingerprint(signature(t))


def _context(focus, anchor, n):
    target={"sparse":"trend","cost":"volume_shock","unstable":"daily_return","drawdown":"vol12",
            "stop":"pressure","late":"trend","missing":"range_pct"}.get(focus)
    choices = [f for f in dict.fromkeys([target,*CONTEXTS]) if f and f!=anchor]
    return choices[n%len(choices)]


def _from(record, parent, lane, i, tagged, n, existing):
    codes = sorted(record.get("issues",{}),key=lambda x:(-record["issues"][x],x))
    focus = (codes[i%len(codes)] if codes else "challenge")
    origin = "歷史開發復盤" if record else "探索起點"
    direction = "high" if (i//2+n)%2==0 else "low"
    ref = ""
    adverse = None
    if lane=="explore":
        counts=Counter(t["anchor"] for t in existing)
        names=sorted(FEATURES,key=lambda k:(counts[k],mandate.fingerprint([n,k])))
        anchor = names[i%len(names)]
        focus="challenge"
        family = ("event","timing","regime","hold")[i%4]
        origin="低覆蓋研究方向"
    else:
        observed=[x for x in record.get("fields",{}) if x in FEATURES and x not in ("position","body")]
        anchor = (IDEAS.get(focus) or observed or ("range_break","h4_ret","gap"))[0]
        if i%3==1 and observed:
            anchor=observed[i%len(observed)]
        family = {"cost":"hold","late":"timing","sparse":"event","unstable":"regime","negative":"contrast",
                  "drawdown":"regime","stop":"timing","timing":"timing"}.get(focus,"event")
        if parent and i%2==0:
            anchor=parent["anchor"]
            direction=parent["direction"]
            if family==parent["family"]:
                family=("timing" if family!="timing" else "hold")
        if lane=="challenge":
            family="contrast"
            direction="low" if direction=="high" else "high"
            if i%3==0 and record.get("patterns"):
                adverse=record["patterns"][(i//3)%len(record["patterns"])]
                anchor=adverse["field"]
                direction=adverse["direction"]
                origin="開發期虧損分組"
        if tagged and i%3==2:
            anchor,ref=tagged[(i//3+n)%len(tagged)]
            origin="獲准閱讀" if ref else "長期使命"
    if anchor in SPECIAL:
        direction="high"
    context=_context(focus,anchor,i//2+n//5)
    condition="high" if (n+i)%2==0 else "low"
    state=FEATURES[context]+("偏高" if condition=="high" else "偏低")
    event=FEATURES[anchor]+("" if anchor in SPECIAL else "偏高" if direction=="high" else "偏低")
    question=f"{event}且{state}時，{FAMILIES[family]}？"
    if family=="hold":
        question=f"{event}後，等待日線走弱才退出能否降低交易成本？"
    elif family=="contrast":
        question=(f"{event}比一般區間突破更有效嗎？" if anchor in SPECIAL
                  else f"{FEATURES[anchor]}偏高與偏低時，哪一組更能覆蓋交易成本？")
    elif family=="timing":
        question=f"{event}後，等價格收復訊號高位再進場，回撤會否減少？"
    need = "breadth" if focus in ("sparse","silent") or anchor in SPECIAL else (
        "quality" if focus=="missing" else "persistence" if family=="hold" else "regime")
    reason = (f"起點研究有 {record['issues'][focus]} 版出現「{review.LABELS.get(focus,focus)}」。"
              if lane!="explore" and focus in record.get("issues",{}) else "檢查未充分研究的交互作用。")
    if adverse:
        reason=(f"起點 V{adverse['version']} 的 {event}組共有 {adverse['observations']} 筆，"
                f"平均 {adverse['flagged']:+.1f} 基點，其餘 {adverse['other']:+.1f} 基點。"
                f"這是從 {adverse['tested']} 個切分得到的線索。新樣本會重估分位數，檢驗方向能否重現。")
    intervention={"hold":"只改為日線轉弱退出","contrast":"改用相反分組或一般區間突破",
                  "timing":"等待價格確認再進場"}.get(family,"加入「"+state+"」的分組條件")
    return dict(lane=lane,anchor=anchor,context=context,condition=condition,direction=direction,
                family=family,focus=focus,origin=origin,reading=ref,need=need,question=question,
                why=reason+BIASES[family],prediction="與只使用「"+event+"」的對照相比，改版的扣費淨回報應提高且回撤不擴大。",
                falsifier="固定樣本與成本後，改版未改善對照或無法跨段重現，撤回這項解釋。",
                experiment="先測單一事件，再"+intervention+"。獨立留出兩隻股票，之後可檢驗新的進出場機制。",
                parent=record.get("run"),generator="local")


def score(t, old, available, goal, cloud, attempt_count=0):
    sim = max((similarity(t,x) for x in old),default=0.)
    if t["lane"]=="explore":
        why=.6
    else:
        why=1. if t.get("origin")=="開發期虧損分組" else .96 if t.get("parent") and t.get("focus")!="challenge" else .60
    matched = _tags(goal)
    parts=dict(cause=why,information=round(1.-.35*sim,4),data=min(1.,available/(8 if t["need"]=="breadth" else 6)),
               novelty=round(1.-sim,3),feasible=.85 if t["need"]=="breadth" else 1.,
               mission=1. if not matched or t["anchor"] in matched else .3)
    raw = round(sum(WEIGHTS[x]*v for x,v in parts.items())*100,2)
    # A direction loses priority after repeated inconclusive development. Never score on holdout returns.
    penalty=min(25,attempt_count*6)
    return dict(parts=parts,similarity=sim,penalty=penalty,score=round(max(0,raw-penalty),2),
                estimate="按本題預留及每日餘額，見費用頁" if cloud else "本機計算 · US$0")


def allocation(rating,cfg,available_cap=None):
    """Allocate only from the approved envelope, before any market outcome is known."""
    limit=cfg["rounds"]
    rounds=min(limit,12 if rating["score"]>=80 else 10 if rating["score"]>=65 else 8)
    cap=0.
    if cfg["cloud"]:
        ceiling=min(cfg["daily"],cfg["monthly"])
        if available_cap is not None:
            ceiling=min(ceiling,available_cap)
        cap=round(ceiling*rounds/limit,6)
    return rounds,cap


def _rated(t,history,available,cfg,failed):
    rating=score(t,history,available,cfg["goal"],cfg["cloud"],failed)
    rounds,cap=allocation(rating,cfg)
    rating["estimate"]=f"最多 {rounds} 版 · "+(
        f"題目上限 US$ {cap:.2f}，仍受 Winter 單題及共用餘額限制" if cfg["cloud"] else "本機計算 · US$0")
    return rating


def propose(db, available, catalog, *, external=()):
    now=store.now()
    cfg=store.control(db)["config"]
    # Reopen a branch only when the approved data inventory actually changes.
    db.execute("""UPDATE cr_topics SET status='queued',catalog=?,updated=?,reason='資料版本更新，重新檢查。'
               WHERE status='shelved' AND catalog<>? AND run IS NULL""",(catalog,now,catalog))
    rows = [dict(r) for r in db.execute("SELECT * FROM cr_topics ORDER BY id DESC LIMIT 500")]
    lookup={r["run"]:json.loads(r["plan"]) for r in rows if r["run"]}
    existing=[json.loads(r["plan"]) for r in rows if r["run"] or r["status"]=="queued"]
    evidence = review.memory(db)
    from .evidence_quality import consecutive
    same_catalog={r["run"] for r in rows if r["catalog"]==catalog}
    past=consecutive(evidence,lookup,same_catalog)
    tags=[(f,"") for f in _tags(cfg["goal"])]
    for r in readings(db):
        tags.extend((f,r["id"]) for f in _tags(r["title"]+" "+r["body"]))
    n=len(evidence)+len(lookup)
    counts=Counter(r["lane"] for r in rows if r["status"]=="queued")
    for prev in rows:
        if prev["status"]!="queued":
            continue
        t=json.loads(prev["plan"])
        rating=_rated(t,list(lookup.values()),available,cfg,past[t["anchor"]])
        t["rating"]=rating
        if past[t["anchor"]]>=3:
            db.execute("UPDATE cr_topics SET status='shelved',updated=?,reason=? WHERE id=?",
                       (now,"開發證據連續不足，待新資料再考慮。",prev["id"]))
            counts[t["lane"]]-=1
        else:
            db.execute("UPDATE cr_topics SET plan=?,score=?,updated=?,catalog=? WHERE id=?",
                       (store.encode(t),rating["score"],now,catalog,prev["id"]))
    added=0
    def insert(t, force=False):
        nonlocal added
        lane=t["lane"]
        if past[t["anchor"]]>=3 or (not force and counts[lane]>=5):
            return
        if any(similarity(t,x)>=.90 for x in existing):
            return
        rating=_rated(t,list(lookup.values()),available,cfg,past[t["anchor"]])
        t["rating"]=rating
        k=key(t)
        # The original relationship is kept even if an older idea is re-opened for new data.
        result=db.execute("""INSERT INTO cr_topics(key,lane,parent,status,score,plan,created,updated,catalog)
                   VALUES(?,?,?,'queued',?,?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET status='queued',parent=excluded.parent,lane=excluded.lane,
                   plan=excluded.plan,catalog=excluded.catalog,updated=excluded.updated,reason='',score=excluded.score
                   WHERE cr_topics.run IS NULL AND cr_topics.status='retired' AND cr_topics.reason LIKE '使命已修改%'""",
                   (k,lane,t["parent"],rating["score"],store.encode(t),now,now,catalog))
        if result.rowcount:
            counts[lane]+=1
            existing.append(t)
            added+=1
    for plan in external:
        insert(plan,True)
    if evidence and evidence[0]["run"] in lookup:
        current=evidence[0]
        for lane in ("challenge","deepen"):
            # Generate a direct response to the latest failure even when the old queue is full.
            if any(r["status"]=="queued" and r["lane"]==lane and r["parent"]==current["run"] for r in rows):
                continue
            before=added
            for i in range(6):
                child=_from(current,lookup[current["run"]],lane,i,tags,n,existing)
                if past[child["anchor"]]<3:
                    insert(child,True)
                if added>before:
                    break
    for lane in LANES:
        db.execute("""UPDATE cr_topics SET status='retired',reason='同方向已有資訊量更高的課題。',updated=?
                   WHERE id IN (SELECT id FROM cr_topics WHERE status='queued' AND lane=? ORDER BY score DESC,id DESC LIMIT -1 OFFSET 10)""",
                   (now,lane))
    for lane in LANES:
        for i in range(60):
            if counts[lane]>=5:
                break
            record=evidence[0 if not i else i%min(5,len(evidence))] if evidence else {}
            parent=lookup.get(record.get("run"))
            idea=_from(record,parent,lane,i,tags,n,existing)
            insert(idea)
    if added:
        store.log(db,"agenda",f"已新增 {added} 個可反駁課題，按開發證據與可用資料排序。")
    return added


def choose(db):
    recent=[r[0] for r in db.execute("""SELECT lane FROM cr_topics WHERE run IS NOT NULL
                                      ORDER BY updated DESC,id DESC LIMIT 20""")]
    candidates=[dict(r) for r in db.execute("SELECT * FROM cr_topics WHERE status='queued' ORDER BY score DESC,id")]
    if not candidates:
        return None
    debt={k:round((len(recent)+1)*v-recent.count(k),5) for k,v in MIX.items()}
    # Once evidence exists the highest deficit has priority. Score breaks ties.
    latest=db.execute("SELECT run FROM cr_reviews ORDER BY at DESC,rowid DESC LIMIT 1").fetchone()
    def priority(r):
        linked=bool(latest and latest[0]==r["parent"])
        return (debt[r["lane"]],r["score"]+(8 if linked else 0),r["id"])
    winner=max(candidates,key=priority)
    winner.update(plan=json.loads(winner["plan"]),debt=debt)
    winner["why"]=f"近 {len(recent)} 題中「{LANES[winner['lane']]}」佔 {recent.count(winner['lane'])} 題，目標 {MIX[winner['lane']]:.0%}。本題 {winner['score']:.1f} 分。"
    if latest and latest[0]==winner["parent"]:
        winner["why"]+="直接回應上一輪的開發證據，排序另加 8 分。"
    return winner


def prompt(t):
    return " ".join(t[k] for k in ("question","why","prediction","experiment","falsifier"))[:1150]


def fusion_proposal(project, history, development, *, memory=True, excluded=()):
    """Use Alpha Lab development receipts as sources for the daily research mandate."""
    from ..fusion_research import agenda
    return agenda.decide(project, history, development, memory=memory, excluded=excluded)
