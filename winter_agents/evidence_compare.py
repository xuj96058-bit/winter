"""One fixed, user-triggered ten-case comparison. No background or automatic retries."""
import json
from pathlib import Path
import math
from datetime import UTC,datetime
import runtime
from . import evidence_eval as ev, research_exam_cloud as cloud, research_budget as budget, paid_calls

PACKET="a91c1022d3b005b6fe9e3506d83d8b4fa893ebd14d3c73156b89f851c9d2c40f"
LIMIT=.50
JOB="market-eval-"+PACKET[:20]
LAB=Path(__file__).resolve().parents[1]/"research_eval"/ev.VERSION


def _one(q, key):
    prompt={"q1":q}
    payload=cloud.request(prompt,"sol")
    inputs,outputs,rates,estimated=paid_calls._reserve_cost(payload)
    if estimated or payload["model"]!="gpt-6.2-sol" or payload.get("store") is not False:
        raise ValueError("rate or model not verified")
    if rates[0]<5. or rates[1]<10.:raise ValueError("budget rate below policy")
    db=budget._file(None)
    res=budget.reserve_paid_call(db,job_id=JOB,stage="market_single",
                  requested_usd=math.ceil((inputs+outputs)*1e6)/1e6,
                  job_limit_usd=min(LIMIT,budget.task_limit_for_path(db)))
    if not res: raise paid_calls.PaidBudgetError("budget")
    rid=res["reservation_id"]
    budget.mark_call_in_flight(db,rid)
    try:
        with paid_calls.covered_stage(rid):
            pred,receipt=cloud.call(key,JOB,"sol",prompt)
    except Exception as exc:
        released=getattr(exc,"http_status",None) in (400,401,402,403,404,422,429)
        budget.settle_paid_call(db,rid,actual_usd=None,released=released,conservative_estimate=not released)
        raise
    budget.settle_paid_call(db,rid,actual_usd=receipt["usd"])
    return pred["q1"],receipt


def records(root):
    path=root/"data/evidence_eval"/JOB
    saved={}
    for f in sorted(path.glob("*.json")):
        v=json.loads(f.read_bytes())
        if v["packet"]!=PACKET or v["id"]!=f.stem or v["receipt"]["job_id"]!=JOB:raise ValueError("不一致的紀錄")
        saved[v["id"]]=v
    return saved


def run(root,key,callback):
    public,receipt=ev.read(LAB,"validation")
    if receipt["packet"]!=PACKET or not key or not key.startswith("sk-") or cloud.MODEL!="gpt-6.2-sol":
        raise ValueError("unverified key or package")
    items=sorted(public["inputs"].items())[:10]
    base=root/"data/evidence_eval"/JOB
    base.mkdir(parents=True,exist_ok=True)
    with runtime.try_file_lock(base/"run.lock") as held:
        if not held:raise ValueError("busy")
        done=records(root)
        for index,(qid,q) in enumerate(items,1):
            path=base/(qid+".json")
            if qid not in done:
                # Leave the marker on any ambiguous provider outcome. No resend after a crash.
                with (base/(qid+".attempt")).open("x",encoding="ascii") as f:
                    f.write(datetime.now(UTC).isoformat())
                answer,receipt=_one(q,key)
                item={"id":qid,"packet":PACKET,"prediction":answer,"receipt":receipt}
                if key in ev.exam.compact(item):raise ValueError("received secret")
                with path.open("x",encoding="utf8") as f:f.write(ev.exam.compact(item))
                done[qid]=item
            callback(index)
        response={"gpt":dict(packet=PACKET,answers={k:done[k]["prediction"] for k,q in items})}
        return ev.submit(root,LAB,"validation",response)[0]


def controls(st,root):
    from early_winter.workbench.settings import connection_values
    provider,model,_,valid,_=connection_values()
    key=st.session_state.get("ai_api_key","").strip()
    ready=provider=="openai" and valid and model==cloud.MODEL and bool(key)
    with st.container(border=True):
        st.markdown("**固定十題 · 與本機 Qwen 對照**")
        st.caption("使用本分頁的 OpenAI gpt-6.2-sol。只傳送驗證集首十題的公開行情，各自作答一次。整批 Winter 帳本上限 US$0.50，同時受原有研究及每日限額約束。")
        saved=records(root)
        if not ready and len(saved)<10:st.caption("請在原有設定分頁套用對應的 OpenAI 連線。")
        if st.button("執行 GPT 十題對照（上限 US$0.50）",key="ev-confirm-ten",disabled=not ready or len(saved)>=10):
            bar=st.progress(len(saved)/10)
            try:
                summary=run(root,key,lambda i:bar.progress(i/10))
                st.success(f"十題中有 {summary['strict']} 題答案及證據均正確。")
            except Exception:
                st.warning("因預算、連線、版本或待核對的請求而停止。結果不明的項目不會重送。")
            saved=records(root)
        if saved:
            total=sum(v["receipt"]["usd"] for v in saved.values())
            st.write(f"已收到 {len(saved)} / 10 份回答　帳本估算 USD {total:.6f}")
