"""Explicit, validation-only comparisons. No background calls or automatic retries."""
import json
from pathlib import Path
import math
import re
from datetime import UTC,datetime
from uuid import uuid4
import runtime
from . import evidence_eval as ev, research_exam_cloud as cloud, research_budget as budget, paid_calls

PACKET="a91c1022d3b005b6fe9e3506d83d8b4fa893ebd14d3c73156b89f851c9d2c40f"
LIMIT=.50
JOB="market-eval-"+PACKET[:20]
VALIDATION="market-validation-"+PACKET[:20]
LAB=Path(__file__).resolve().parents[1]/"research_eval"/ev.VERSION


def _one(q, key, marker, *, job=JOB, ceiling=LIMIT):
    prompt={"q1":q}
    payload=cloud.request(prompt,"sol")
    inputs,outputs,rates,estimated=paid_calls._reserve_cost(payload)
    if (estimated or payload["model"]!="gpt-6.2-sol" or payload.get("store") is not False
            or key in ev.exam.compact(payload)):
        raise ValueError("rate or model not verified")
    if rates[0]<5. or rates[1]<10.:raise ValueError("budget rate below policy")
    if marker.exists():raise ValueError("unresolved attempt")
    db=budget._file(None)
    res=budget.reserve_paid_call(db,job_id=job,stage="market_single",
                  requested_usd=math.ceil((inputs+outputs)*1e6)/1e6,
                  job_limit_usd=min(ceiling,budget.task_limit_for_path(db)))
    if not res: raise paid_calls.PaidBudgetError("budget")
    rid=res["reservation_id"]
    started=False
    try:
        # A refused reservation leaves no attempt. Keep a marker on any uncertain outcome.
        with marker.open("x",encoding="ascii") as f:
            f.write(datetime.now(UTC).isoformat())
        budget.mark_call_in_flight(db,rid)
        started=True
        with paid_calls.covered_stage(rid):
            pred,receipt=cloud.call(key,job,"sol",prompt)
    except Exception as exc:
        released=not started or getattr(exc,"http_status",None) in (400,401,402,403,404,422,429)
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
                answer,receipt=_one(q,key,path.with_suffix(".attempt"))
                item={"id":qid,"packet":PACKET,"prediction":answer,"receipt":receipt}
                if key in ev.exam.compact(item):raise ValueError("received secret")
                with path.open("x",encoding="utf8") as f:f.write(ev.exam.compact(item))
                done[qid]=item
            callback(index)
        response={"gpt":dict(packet=PACKET,answers={k:done[k]["prediction"] for k,q in items})}
        return ev.submit(root,LAB,"validation",response)[0]


def _cases(count):
    if type(count) is not int or not 1 <= count <= 150:
        raise ValueError("驗證題數須為 1 至 150。")
    public, receipt = ev.read(LAB, "validation")
    if (public["tag"] != "validation" or receipt["packet"] != PACKET or cloud.MODEL != "gpt-6.2-sol"
            or len(public["inputs"]) != 150):
        raise ValueError("驗證集版本不符。")
    return dict(sorted(public["inputs"].items())[:count])


def _checked_record(row, qid, question):
    receipt = row["receipt"]
    answer = row["prediction"]
    if (row["packet"] != PACKET or row["id"] != qid
            or not re.fullmatch(VALIDATION + "-[0-9a-f]{32}", receipt["job_id"])
            or not re.fullmatch(re.escape(cloud.MODEL) + r"(?:-\d{4}-\d{2}-\d{2})?", receipt["model"])
            or receipt["request_sha256"] != ev.digest(cloud.request({"q1":question}, "sol"))
            or type(receipt["usd"]) not in (int, float) or not math.isfinite(receipt["usd"]) or receipt["usd"] < 0
            or not isinstance(answer, dict) or set(answer) != {"value", "refs"}
            or not isinstance(answer["value"], str) or not isinstance(answer["refs"], list)
            or any(ref not in [e["ref"] for e in question["evidence"]] for ref in answer["refs"])
            or row["seal"] != ev.digest([qid, receipt, answer])):
        raise ValueError("自選題數答卷未通過核對。")
    return row


def _saved(base, cases):
    saved = {}
    for qid, question in cases.items():
        path = base / (qid + ".json")
        if path.is_file():
            saved[qid] = _checked_record(json.loads(path.read_bytes()), qid, question)
    return saved


def run_validation(root, key, count, callback, *, max_usd):
    """One budget per confirmation, one saved answer per public question across extensions."""
    cases = _cases(count)
    ceiling = min(budget.checked(max_usd), budget.task_limit(), budget.daily_budget_summary()["available_usd"])
    if count == 10:
        ceiling = min(ceiling, LIMIT)
    job = VALIDATION + "-" + uuid4().hex
    day = budget.hk_today()
    base = root / "data/evidence_eval" / VALIDATION
    base.mkdir(parents=True, exist_ok=True)
    with runtime.try_file_lock(base / "run.lock") as held:
        if not held:
            raise ValueError("busy")
        done = _saved(base, cases)
        for index, (qid, question) in enumerate(cases.items(), 1):
            if qid not in done:
                if not key or not key.startswith("sk-") or budget.hk_today() != day:
                    raise ValueError("connection or date changed")
                path = base / (qid + ".json")
                answer, receipt = _one(question, key, path.with_suffix(".attempt"), job=job, ceiling=ceiling)
                row = dict(packet=PACKET, id=qid, prediction=answer, receipt=receipt,
                           seal=ev.digest([qid, receipt, answer]))
                if receipt["job_id"] != job or key in ev.exam.compact(row):
                    raise ValueError("invalid receipt")
                done[qid] = _checked_record(row, qid, question)
                with path.open("x", encoding="utf8") as f:
                    f.write(ev.exam.compact(row))
            callback(index)
        response = {"gpt":dict(packet=PACKET, answers={qid:done[qid]["prediction"] for qid in cases})}
        return ev.submit(root, LAB, "validation", response)[0]


def _custom_controls(st, root, key, ready):
    with st.container(border=True):
        st.markdown("**自選驗證題數 · 單一 GPT**")
        count = st.number_input("驗證集前幾題", 1, 150, 1, step=1, key="ev-validation-count")
        cases = _cases(count)
        base = root / "data/evidence_eval" / VALIDATION
        saved = _saved(base, cases)
        pending = count - len(saved)
        blocked = any((base / (qid + ".attempt")).exists() for qid in cases if qid not in saved)
        cap = min(budget.task_limit(), budget.daily_budget_summary()["available_usd"])
        if count == 10:
            cap = min(cap, LIMIT)
        st.caption("這份答卷與固定十題分開保存。只向 OpenAI gpt-6.2-sol 傳送驗證集各題的公開行情。"
                   "增加題數時沿用這份答卷已存的答案。預算不足時保留進度，未確認的請求不會重送。")
        if blocked:
            st.warning("上次有一題的結果未能確認，請先核對該筆請求。")
        elif pending and not ready:
            st.caption("請先在設定套用 OpenAI gpt-6.2-sol 連線。")
        label = (f"付費試答剩餘 {pending} 題（本次上限 US${cap:.6f}）" if pending else
                 "核對已存答卷（不發送請求）")
        confirm = f"ev-confirm-validation-{count}-{pending}-{cap:.6f}"
        if st.button(label, key=confirm, disabled=blocked or bool(pending and (not ready or cap <= 0))):
            bar = st.progress(0.)
            try:
                score = run_validation(root, key if pending else "", count, lambda i:bar.progress(i/count),
                                       max_usd=cap if pending else 0.)
                st.success(f"已交 {score['submitted']} 題，其中 {score['strict']} 題答案及證據均正確。"
                           f"完整試卷共 {score['total']} 題，未作答題目計入總分母。")
            except paid_calls.PaidBudgetError:
                st.warning("本次或今日預算不足，已在下一題送出前停止。")
            except Exception:
                st.warning("驗證已停止。請核對連線、試卷版本及待確認的請求。")
            saved = _saved(base, cases)
        total = sum(r["receipt"]["usd"] for r in saved.values())
        st.write(f"自選答卷已存 {len(saved)} / {count} 題　已存答案估算 US${total:.6f}")


def controls(st,root):
    from early_winter.workbench.settings import connection_values
    provider,model,_,valid,_=connection_values()
    key=st.session_state.get("ai_api_key","").strip()
    ready=provider=="openai" and valid and model==cloud.MODEL and bool(key)
    with st.container(border=True):
        st.markdown("**固定十題 · 與已存答卷對照**")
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
    _custom_controls(st,root,key,ready)
