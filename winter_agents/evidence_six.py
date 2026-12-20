"""Precommitted market-2 comparison. One task and one budget across all arms.

The paid runner reads public inputs only. The separate scoring pass never calls
a model. No private memory, credentials on disk, broker or scheduled triggers.
"""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, UTC
from decimal import Decimal
import json
import math
from pathlib import Path
import re
from threading import Event, Thread, Lock

import runtime
from . import evidence_compare as ten, research_exam as exam, research_exam_cloud as cloud
from . import evidence_eval as ev, paid_calls, research_budget as budget

PACKET=ten.PACKET
JOB="market-six-v1-"+PACKET[:20]
MAX_NEW=3.00
DRAFT="sol"
REVIEWERS=("team_no_memory","team")
ADJ="team_adjudication"
POLICY="market-2-v1-verified-math-majority"
ZERO={"value":"NA","refs":[]}


def spool(root):
    base=Path(root)/"data/evidence_eval"/JOB
    if not base.resolve().is_relative_to(Path(root).resolve()):raise ValueError("spool")
    return base


def public_cases():
    doc,r=ev.read(ten.LAB,"validation")
    if (r["packet"]!=PACKET or len(doc["inputs"])!=150 or cloud.MODEL!="gpt-6.2-sol"
        or set(doc["inputs"])!={k for k in doc["inputs"] if re.fullmatch("[0-9a-f]{18}",k)}):
        raise ValueError("unexpected validation packet")
    return doc["inputs"]


def _num(answer):
    try:
        return exam.arithmetic(answer["value"])
    except (KeyError,ValueError,TypeError,ArithmeticError,SyntaxError,RecursionError):
        return None


def _validated(q,ans):
    if (not isinstance(ans,dict) or set(ans)!={"value","refs"} or not isinstance(ans["value"],str)
        or len(ans["value"])>200 or not isinstance(ans["refs"],list)
        or any(i not in [e["ref"] for e in q["evidence"]] for i in ans["refs"])):
        raise ValueError("answer shape")
    return ans


def tool(q,ans):
    """Run decimal formula, align uniquely identifiable operands to source rows.
    No task-specific formulas, labels or case IDs. Keep direct numeric answers.
    """
    ans=_validated(q,ans)
    if ans["value"].strip().upper()=="NA":return dict(ZERO)
    num=_num(ans)
    if num is None:return None
    refs=set(ans["refs"])
    source={}
    for row in q["evidence"]:
        if exam.utc(row["available_at"])>exam.utc(q["as_of"]):raise ValueError("future")
        for val in re.findall(r"\d+(?:\.\d+)?",row["text"]):
            source.setdefault(Decimal(val),set()).add(row["ref"])
    # No inferred links for ambiguous matches or common scaling constants.
    vs=re.findall(r"\d+(?:\.\d+)?",ans["value"])
    if len(vs)>1:
        for v in map(Decimal,vs):
            m=source.get(v,set())
            if len(m)==1 and v not in {0,1,10,100,1000,10000,1000000}:refs.update(m)
    return {"refs":sorted(refs),"value":format(num,"f")} if refs else None


def _same(a,b):
    if not a or not b or set(a["refs"])!=set(b["refs"]):return False
    if a==b==ZERO:return True
    x,y=_num(a),_num(b)
    return x is not None and y is not None and abs(x-y)<=Decimal("0.000001")


def _input(q,arm,prior):
    v=dict(q)
    if arm!=DRAFT:
        pred=prior[DRAFT]["prediction"]
        v.update(draft=pred,checks={"calculator":tool(q,pred),
                 "duplicate_citation":len(set(pred["refs"]))!=len(pred["refs"])})
        if arm in ("team",ADJ):v["method_notes"]=cloud.memory_for(q["question"])
        if arm==ADJ:
            v["independent_reviews"]=[prior[a]["prediction"] for a in REVIEWERS]
            v["review_task"]="研究風控覆核。各方未達一致。重算、核對資料時點及所需來源後裁決。"
    return {"q1":v}


def _combine(q,prior):
    if not all(a in prior for a in (DRAFT,*REVIEWERS)):return None
    checked=[tool(q,prior[a]["prediction"]) for a in ("team","team_no_memory",DRAFT)]
    # Agreement requires matching evidence and numerical equivalence, including abstentions.
    for i,a in enumerate(checked):
        if any(_same(a,b) for b in checked[i+1:]):return a
    if ADJ in prior:return tool(q,prior[ADJ]["prediction"])
    return None


def _file(root,arm,k):
    return spool(root)/arm/(k+".json")


def _prior(root,k,q,old):
    result={}
    for a in (DRAFT,*REVIEWERS,ADJ):
        p=_file(root,a,k)
        using=a==DRAFT and k in old
        if not using and not p.is_file():continue
        row=old[k] if using else json.loads(p.read_bytes())
        receipt=row["receipt"]
        payload=cloud.request(_input(q,a,result),a)
        if (row["packet"]!=PACKET or row["id"]!=k or receipt["model"]!=cloud.MODEL or
            receipt["job_id"]!=(ten.JOB if using else JOB) or
            receipt["request_sha256"]!=exam.digest(payload) or
            (not using and (row["arm"]!=a or row["seal"]!=exam.digest([a,k,receipt,row["prediction"]])))):
            raise ValueError("unverified receipt")
        _validated(q,row["prediction"])
        result[a]=row
    return result


def _one(root,key,k,q,a,prior):
    p=_file(root,a,k)
    inputs=_input(q,a,prior)
    payload=cloud.request(inputs,a)
    x,y,rates,est=paid_calls._reserve_cost(payload)
    if (est or tuple(rates)!=(5.0,10.0) or payload.get("store") is not False or
        payload["model"]!="gpt-6.2-sol" or key in exam.compact(payload)):
        raise ValueError("unverified payload")
    p.parent.mkdir(parents=True,exist_ok=True)
    lock=p.with_suffix(".attempt")
    if p.exists() or lock.exists():raise ValueError("unresolved attempt")
    db=budget._file(None)
    res=budget.reserve_paid_call(db,job_id=JOB,stage="six_"+a,requested_usd=math.ceil((x+y)*1e6)/1e6,
                     job_limit_usd=min(MAX_NEW,budget.task_limit_for_path(db)))
    if not res:raise paid_calls.PaidBudgetError("limit")
    rid=res["reservation_id"]
    started=False
    try:
        with lock.open("x",encoding="ascii") as f:f.write(datetime.now(UTC).isoformat())
        budget.mark_call_in_flight(db,rid)
        started=True
        with paid_calls.covered_stage(rid):response,receipt=cloud.call(key,JOB,a,inputs)
    except Exception as ex:
        released=not started or getattr(ex,"http_status",None) in (400,401,402,403,404,422,429)
        budget.settle_paid_call(db,rid,actual_usd=None,released=released,conservative_estimate=not released)
        if released and started:lock.unlink(missing_ok=True)
        raise
    budget.settle_paid_call(db,rid,actual_usd=receipt["usd"])
    ans=_validated(q,response["q1"])
    row=dict(id=k,packet=PACKET,arm=a,receipt=receipt,prediction=ans,
             seal=exam.digest([a,k,receipt,ans]),completed_at=datetime.now(UTC).isoformat())
    if key in exam.compact(row):raise ValueError("secret")
    with p.open("x",encoding="utf8") as f:f.write(exam.compact(row))
    return row


def run(root,key,stop,progress):
    if not key or not key.startswith("sk-"):raise ValueError("key required")
    cases=public_cases()
    old=ten.records(root)
    if set(old)!=set(sorted(cases)[:10]):raise ValueError("missing ten receipts")
    base=spool(root)
    base.mkdir(parents=True,exist_ok=True)
    day=budget.hk_today()
    mutex=Lock()
    status=dict(complete=0,requests=0,issue=None)
    def one(k):
        q=cases[k]
        prior=_prior(root,k,q,old)
        order=REVIEWERS if int(k,16)%2 else REVIEWERS[::-1]
        for a in (DRAFT,*order,ADJ):
            if a==ADJ and _combine(q,prior) is not None:break
            if a in prior:continue
            if stop.is_set():return
            if budget.hk_today()!=day:raise ValueError("date changed")
            prior[a]=_one(root,key,k,q,a,prior)
            with mutex:status["requests"]+=1
        with mutex:
            status["complete"]+=1
            progress(dict(status))
    with runtime.try_file_lock(base/"active.lock") as held:
        if not held:raise RuntimeError("already running")
        policy=base/"protocol.json"
        protocol=dict(packet=PACKET,policy=POLICY,model=cloud.MODEL,method=exam.digest(cloud.METHODS),
             instructions=exam.digest([exam.INSTRUCTION,cloud.REVIEW]),module=exam.digest(Path(__file__).read_text(encoding="utf8")),ceiling=MAX_NEW)
        if not policy.exists():
            with policy.open("x",encoding="utf8") as f:f.write(exam.compact(protocol))
        elif json.loads(policy.read_bytes())!=protocol:raise ValueError("policy changed")
        with ThreadPoolExecutor(max_workers=3,thread_name_prefix="winter-validation") as pool:
            todo=iter(sorted(cases))
            pending=set()
            while True:
                while not stop.is_set() and len(pending)<3 and (k:=next(todo,None)) is not None:
                    pending.add(pool.submit(one,k))
                if not pending:break
                done,pending=wait(pending,return_when=FIRST_COMPLETED)
                for task in done:
                    try:task.result()
                    except Exception as ex:
                        stop.set()
                        status["issue"]="budget" if isinstance(ex,paid_calls.PaidBudgetError) else type(ex).__name__
    if status["complete"]<150 and not status["issue"]:status["issue"]="stopped"
    return status


def collect(root):
    cases=public_cases()
    old=ten.records(root)
    answers={a:dict(packet=PACKET,answers={}) for a in ev.ARMS}
    costs={a:0.0 for a in (DRAFT,*REVIEWERS,ADJ)}
    calls={a:0 for a in costs}
    for k,q in sorted(cases.items()):
        path=_file(root,"qwen",k)
        if path.exists():
            r=json.loads(path.read_bytes())
            if r["packet"]!=PACKET or r["id"]!=k or r["model"]!="Qwen3.5-9B Q4_K_M":raise ValueError("qwen")
            answers["qwen"]["answers"][k]=_validated(q,r["prediction"])
        prior=_prior(root,k,q,old)
        for a,row in prior.items():
            if a!=DRAFT or k not in old:
                costs[a]+=row["receipt"]["usd"]
                calls[a]+=1
            if a==ADJ:continue
            ans=row["prediction"]
            tag={DRAFT:"gpt","team_no_memory":"team_base","team":"team_memory"}[a]
            answers[tag]["answers"][k]=ans
            if a==DRAFT:answers["gpt_tools"]["answers"][k]=tool(q,ans)
        combined=_combine(q,prior)
        if combined or ADJ in prior:answers["winter"]["answers"][k]=combined
    return {a:r for a,r in answers.items() if r["answers"]},dict(usd={a:round(v,7) for a,v in costs.items()},calls=calls)


class Session:
    def __init__(self):
        self.state=dict(complete=0,requests=0,issue=None)
        self.stop=Event()
        self.active=False

    def launch(self,root,key):
        if self.active:raise ValueError("busy")
        self.active=True
        def worker():
            try:self.state=run(root,key,self.stop,lambda s:setattr(self,"state",s))
            except Exception as exc:self.state=dict(self.state,issue=type(exc).__name__)
            finally:self.active=False
        Thread(target=worker,daemon=True,name="winter-validation-once").start()


def controls(st,root):
    from early_winter.workbench.settings import connection_values
    with st.container(border=True):
        st.markdown("**150 題 · 六組配對驗證**")
        st.caption("每題只用題內公開行情，共用 GPT 初稿。工具組以精確算術及數字來源校核初稿。兩組各自覆核，只有一組可查固定方法筆記。Winter 數值流程按答案及引證表決，分歧時再交風控覆核。這項測試不涵蓋完整開放式投研。")
        st.caption("雲端部分沿用已核對的十題。每題最多四次呼叫，手動啟動，無自動重送。只發送題內公開資料、方法及當題作答。")
        provider,model,_,valid,_=connection_values()
        key=st.session_state.get("ai_api_key","").strip()
        ready=provider=="openai" and model==cloud.MODEL and valid and bool(key)
        cap=min(MAX_NEW,budget.task_limit(),budget.daily_budget_summary()["available_usd"])
        sess=st.session_state.get("market-six-session")
        done=bool(sess and sess.state["complete"]==150)
        st.caption(f"單項合計最多 US$3，受每日餘額限制。現時額度上界 US${cap:.2f}。Qwen 欄僅供歷史答卷比對。")
        if st.button("執行或續跑 150 題雲端對照",key="ev-six-run",type="primary",
                     disabled=not ready or bool(sess and sess.active) or done or cap<=0):
            sess=Session()
            st.session_state["market-six-session"]=sess
            sess.launch(root,key)
        if sess:
            now=sess.state
            st.progress(now["complete"]/150,text=f"已完成 {now['complete']} / 150 題　本次新增 {now['requests']} 個回覆")
            if sess.active and st.button("停止後續驗證請求"):sess.stop.set()
            if now["issue"]:st.warning("已停止，請檢查預算或連線。保留已完成紀錄。"+now["issue"])
        if st.button("核對各組回執及進度"):
            runs,stats=collect(root)
            st.write({a:len(r["answers"]) for a,r in runs.items()})
            st.caption("本次雲端新增用量估算 USD %.6f"%sum(stats["usd"].values()))
            if len(runs)==6 and all(len(r["answers"])==150 for r in runs.values()):
                st.dataframe(ev.submit(root,ten.LAB,"validation",runs),hide_index=True,alt="六組正式交卷")
