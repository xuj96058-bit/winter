"""Independent issuer split for new, reproducible market-data questions.

The historical inputs have previously existed on this machine. They are not
unknown future outcomes. The holdout answer file stays outside Winter.
"""
from collections import Counter,defaultdict
from contextlib import closing
from datetime import datetime, UTC
from hashlib import sha256
import json
import math
import random
import secrets
import sqlite3
from . import research_exam as exam

ARMS={"qwen":"歷史 Qwen","gpt":"單一 GPT","gpt_tools":"GPT 與計算工具",
      "team_base":"GPT 覆核（無筆記）","team_memory":"GPT 覆核（有方法筆記）","winter":"Winter 數值覆核流程"}
RUBRIC={"事實與數字":25,"來源":20,"金融模型":15,"行業分析":15,"反證及風險":10,"證據缺口":10,"清晰度":5}
OPEN_TASKS=[
    "根據截止時點已取得的原始財報重建營收、毛利率及現金流。列出市場預期的來源及取得時間，缺少預期時說明估值限制。",
    "比較兩間同行的資本效率並調整一次性項目，提供可重算的估值區間、兩種相反解釋及推翻條件。",
    "對同一事件核對機構研究和原始公告。列出關鍵分歧、財務模型影響及待補證據，禁止混用後續修訂。"]
VERSION="market-2"
POLICY="按附件口徑作答。每列 value 填數值字串或 NA，refs 填所需證據編號字串陣列。資料不足時 refs 為空。金額與百分數允許誤差 0.01，百分比以百分數作答。"
digest=exam.digest


def build(root,*,date_key=None):
    """Fresh 150+100 distinct-company cases. Monthly mini-batch uses the same recipe."""
    import pandas as pd
    folder=root/"data/ndxbots_market"
    import re
    key=json.loads((folder/"current.json").read_bytes())["capture"]
    if not re.fullmatch(r"\d{8}T\d+Z-[a-f0-9]{8}",key):raise ValueError("invalid capture")
    f=folder/key
    meta=json.loads((f/"metadata.json").read_bytes())
    path=f/"daily.parquet"
    if sha256(path.read_bytes()).hexdigest()!=meta["panel_sha256"]:raise ValueError("panel hash")
    if date_key and (not re.fullmatch(r"\d{4}-\d{2}",date_key) or meta["as_of"][:7]!=date_key):
        raise ValueError("沒有指定月份的新快照")
    stamps=exam.utc(meta["fetched_at"])
    if stamps>datetime.now(UTC): raise ValueError("future data")
    panel=pd.read_parquet(path)
    dates=sorted(panel.date.unique())
    if pd.Timestamp(dates[-1]).date().isoformat()!=meta["as_of"]:raise ValueError("panel end")
    series={}
    # Do not split two share classes of the same issuer across groups.
    exclude={"US.GOOG","US.FOX","US.NWS","US.QQQ","US.SPY","US.BRK-A"}
    for sym,df in panel[panel.date.isin(dates[-22:])].groupby("code"):
        df=df.sort_values("date")
        if sym in exclude or len(df)!=22 or df.date.nunique()!=22: continue
        if not all(math.isfinite(x) and x>0 for k in ("open","close","low","high","volume","raw_close") for x in df[k]): continue
        series[sym]=df
    order=sorted(series,key=lambda s:digest([VERSION,date_key,s]))
    if date_key:
        from pathlib import Path
        allowed,_=read(Path(__file__).resolve().parents[1]/"research_eval"/VERSION,"validation")
        names={case["question"].split()[0] for case in allowed["inputs"].values()}
        if stamps<=exam.utc(allowed["as_of"]):raise ValueError("需要比驗證批次更新的行情")
        order=[s for s in order if s in names]
    def pack(tag,start,size):
        if len(order)<start+size:raise ValueError("insufficient independent symbols")
        cases=[]; docs={}
        for i,sym in enumerate(order[start:start+size]):
            df=series[sym]
            kind=i%10
            ix=random.Random(digest([tag,sym,i]))
            ids=[];vals=[]
            for j in [0,1,11,20,21]:
                rec=df.iloc[j]
                val={k:round(float(rec[k]),6) for k in ("open","close","low","high","raw_close","volume")}
                did=digest([VERSION,sym,j,meta["panel_sha256"]])[:20]
                docs[did]=dict(id=did,title=sym+" "+rec.date.date().isoformat(),
                    text=("open/high/low/close 為調整價，raw_close 為行情商報價，volume 為股數。"+exam.compact(val)),
                    available_at=stamps.isoformat(),url=meta["price_source"].replace("{symbol}",sym[3:]))
                ids.append(did);vals.append(val)
            a,b,c,d,e=vals
            when=lambda j:docs[ids[j]]["title"].split()[-1]
            today=when(4)
            tasks=[
                (f"{when(1)} 至 {today} 的調整收市回報為多少百分比？",100*(e["close"]/b["close"]-1),[1,4],"%"),
                (f"{today} 成交股數較 {when(3)} 改變多少百分比？",100*(e["volume"]/d["volume"]-1),[3,4],"%"),
                (f"{today} 的調整高低價差除以當日調整開市價是多少百分比？",100*(e["high"]-e["low"])/e["open"],[4],"%"),
                (f"{today} 調整開市較前一交易日 {when(3)} 調整收市跳空多少百分比？",100*(e["open"]/d["close"]-1),[3,4],"%"),
                (f"{when(2)} 的 raw_close 乘當天股數，折合多少百萬美元？",c["raw_close"]*c["volume"]/1e6,[2],"百萬美元"),
                (f"假設 {when(0)} 以調整開市買入，{today} 調整收市賣出，買賣各付成交額 10 bps，淨收益除含費買入額為多少百分比？",100*(e["close"]*.999/(a["open"]*1.001)-1),[0,4],"%"),
                (f"{when(2)} 和 {today} 兩日的 volume 之和是多少股？",c["volume"]+e["volume"],[2,4],"股"),
                (f"{when(1)} 至 {when(2)} 的調整收市回報減去 {when(2)} 至 {today} 的同口徑回報是多少百分點？",100*(c["close"]/b["close"]-e["close"]/c["close"]),[1,2,4],"百分點"),
                (f"{today} 收市瞬間最佳買賣報價差是多少個基點？",None,[],"bps"),
                (f"按 {today} 當日已公布的市場一致 EPS 預期，計算預測市盈率。",None,[],"倍")]
            question,value,needed,unit=tasks[kind]
            gold=[ids[j] for j in needed]
            ix.shuffle(ids)
            cases.append(dict(id=digest([tag,sym,meta["panel_sha256"]])[:18],question=sym+"　"+question,
                              category="abstain" if value is None else "risk" if kind in (2,3,7) else "strategy",
                              scope=ids,gold=gold,answer=value,unit=unit,tolerance=.01,as_of=stamps.isoformat()))
        random.Random(tag).shuffle(cases)
        public={c["id"]:exam.public_input(c,docs) for c in cases}
        return dict(tag=tag,version=VERSION,source_hash=meta["panel_sha256"],as_of=stamps.isoformat(),
                    instruction=POLICY,inputs=public),dict(cases=cases,nonce=secrets.token_hex(32))
    if date_key:return [pack("monthly-"+date_key,0,25)]
    return [pack("validation",0,150),pack("holdout",150,100)]


def freeze(directory,bundles,vault):
    directory.mkdir(exist_ok=True,parents=True)
    vault.mkdir(exist_ok=True,parents=True)
    for public,secret in bundles:
        key=public["tag"]
        dest=vault if key=="holdout" else directory
        secret["packet"]=digest(public)
        receipt={"packet":secret["packet"],"commitment":digest(secret),"count":len(public["inputs"])}
        files=[(directory/(key+".json"),public),(dest/(key+".answers.json"),secret),
               (directory/(key+".receipt.json"),receipt)]
        if any(p.exists() for p,_ in files):raise ValueError("該批次已凍結")
        for p,body in files:
            with p.open("x",encoding="utf8") as out:out.write(exam.compact(body))


def read(directory,tag):
    import re
    if not re.fullmatch(r"validation|holdout|monthly-\d{4}-\d{2}",tag):raise ValueError("tag")
    public=json.loads((directory/(tag+".json")).read_bytes())
    receipt=json.loads((directory/(tag+".receipt.json")).read_bytes())
    if public["tag"]!=tag or digest(public)!=receipt["packet"]:raise ValueError("試卷指紋不符")
    return public,receipt


def blind_packet(public):
    return {"packet":digest(public),"instructions":public["instruction"],"inputs":public["inputs"]}


def _judge(public,secret,receipt,runs):
    if (digest(secret)!=receipt["commitment"] or secret["packet"]!=digest(public)
            or receipt["packet"]!=secret["packet"]):raise ValueError("答案或試卷指紋不符")
    cases=secret["cases"]
    ids={c["id"] for c in cases}
    if ids!=set(public["inputs"]) or not runs or not set(runs)<=set(ARMS): raise ValueError("題目或組別不符")
    scores=[]
    for arm,run in runs.items():
        if run.get("packet")!=secret["packet"] or not isinstance(run.get("answers"),dict):
            raise ValueError("答卷版本不符")
        answers=run["answers"]
        if not answers or set(answers)-ids:raise ValueError("空答卷或未登記的題號")
        if not any(isinstance(x,dict) for x in answers.values()):raise ValueError("組別沒有作答")
        if public["tag"]=="holdout" and set(answers)!=ids:raise ValueError("封存試卷須完整交卷，失敗項交 null")
        counts=Counter()
        for c in cases:
            pred=answers.get(c["id"])
            if not isinstance(pred,dict) or not isinstance(pred.get("refs"),list) or len(str(pred))>2000:pred=None
            g=exam.grade(c,pred)
            for field in ("valid","strict","correct"):counts[field]+=int(g[field])
            if c["category"]=="abstain":counts["insufficient"]+=1;counts["correct_abstention"]+=int(g["strict"])
            elif g["refused"]:counts["false_abstention"]+=1
        scores.append({"arm":arm,"total":len(cases),"submitted":len(answers),"strict":counts["strict"],
                       "correct":counts["correct"],"invalid_or_missing":len(cases)-counts["valid"],
                       "insufficient":counts["insufficient"],"correct_abstention":counts["correct_abstention"],
                       "false_abstention":counts["false_abstention"]})
    return scores


def submit(root,directory,tag,runs,answer_bytes=None):
    public,receipt=read(directory,tag)
    if tag=="holdout" and not answer_bytes:raise ValueError("封存答案須由獨立評閱者提供")
    secret=json.loads(answer_bytes if answer_bytes else (directory/(tag+".answers.json")).read_bytes())
    path=root/"data/evidence_eval/runs.sqlite3"
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=8)) as db,db:
        db.execute("CREATE TABLE IF NOT EXISTS runs(tag TEXT,packet TEXT,submitted TEXT,utc TEXT,result TEXT)")
        db.execute("BEGIN IMMEDIATE")
        if tag=="holdout" and db.execute("SELECT 1 FROM runs WHERE tag='holdout'").fetchone():
            raise ValueError("封存批次已結算，禁止再次評分")
        scores=_judge(public,secret,receipt,runs)
        if tag=="validation" and db.execute("SELECT 1 FROM runs WHERE tag=? AND packet=? AND submitted=?",
                                           (tag,receipt["packet"],digest(runs))).fetchone():
            return scores
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?)",(tag,receipt["packet"],digest(runs),datetime.now(UTC).isoformat(),exam.compact(scores)))
        return scores


def history(root):
    path=root/"data/evidence_eval/runs.sqlite3"
    if not path.is_file():return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        return [{"tag":t,"utc":u,**r} for t,u,p in db.execute("SELECT tag,utc,result FROM runs ORDER BY rowid DESC LIMIT 30") for r in json.loads(p)]


def blind(reports):
    if not 2<=len(reports)<=len(ARMS) or set(reports)-ARMS.keys():raise ValueError("需至少兩個組別")
    order=list(reports)
    secrets.SystemRandom().shuffle(order)
    mapping={secrets.token_hex(5):arm for arm in order}
    if any(not isinstance(v,str) or not v.strip() or len(v)>30000 for v in reports.values()):
        raise ValueError("報告內容不符")
    return {k:reports[arm] for k,arm in mapping.items()},mapping


def human_score(grades,critical=False):
    if set(grades)!=RUBRIC.keys() or any(type(x)!=int or not 0<=x<=5 for x in grades.values()):
        raise ValueError("每項需評 0 至 5 分")
    return {"score":round(sum(RUBRIC[k]*v/5 for k,v in grades.items()),2),"critical":bool(critical),
            "eligible":not critical}
