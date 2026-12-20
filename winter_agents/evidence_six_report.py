"""Read and recheck the fixed validation protocol. No calls to inference or broker APIs."""
from __future__ import annotations
from hashlib import sha256
import json
import math
from pathlib import Path

from . import evidence_six as six
from . import evidence_eval as ev
from . import research_exam as exam

def protocol(root):
    doc=json.loads((six.spool(root)/"protocol.json").read_bytes())
    expected=dict(packet=six.PACKET,policy=six.POLICY,model=six.cloud.MODEL,
                 method=exam.digest(six.cloud.METHODS),instructions=exam.digest([exam.INSTRUCTION,six.cloud.REVIEW]),
                 module=exam.digest(Path(six.__file__).read_text(encoding="utf8")),ceiling=six.MAX_NEW)
    if doc!=expected:raise ValueError("validation protocol changed")
    return doc

def sealed_file(root):
    return six.spool(root)/"validation-audit-v1.json"

def local_hashes(root,cases):
    # Historical reference identifiers only. No local inference engine or weights.
    MODEL_NAME = "Qwen3.5-9B Q4_K_M"
    MODEL_SHA = "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8"
    folder=six.spool(root)/"qwen"
    if {p.stem for p in folder.glob("*.json")}!=set(cases):raise ValueError("local coverage")
    out={}
    for k,q in cases.items():
        p=folder/(k+".json")
        if p.is_symlink() or not p.resolve().is_relative_to(six.spool(root).resolve()):raise ValueError("local path")
        raw=p.read_bytes()
        r=json.loads(raw)
        if (r["packet"]!=six.PACKET or r["id"]!=k or r["model"]!=MODEL_NAME or
                not math.isfinite(r["seconds"]) or not 0<r["seconds"]<1800):
            raise ValueError("local receipt")
        six._validated(q,r["prediction"])
        out[k]=sha256(raw).hexdigest()
    return dict(weights_sha256=MODEL_SHA,model=MODEL_NAME,files=out)

def grade_all(public,secret,receipt,runs):
    if set(runs)!=set(ev.ARMS) or any(set(r["answers"])!=set(public["inputs"]) for r in runs.values()):
        raise ValueError("missing responses")
    scores=ev._judge(public,secret,receipt,runs)
    by_arm={x["arm"]:x for x in scores}
    rows=[]
    for c in secret["cases"]:
        k=c["id"]
        details={}
        for arm,r in runs.items():
            answer=r["answers"][k]
            # Keep failed tool executions in the denominator. A null cannot earn an abstention.
            grade=exam.grade(c,answer)
            details[arm]=dict(prediction=answer,**{n:grade[n] for n in (
                "strict","correct","citation_exact","valid","refused","calculated","omitted","extra")})
        rows.append(dict(id=k,category=c["category"],unit=c["unit"],question=c["question"],
                         reference=c["answer"],refs=[str(c["scope"].index(i)+1) for i in c["gold"]],results=details))
    for arm in runs:
        x=by_arm[arm]
        answers=[r["results"][arm] for r in rows]
        if sum(a["strict"] for a in answers)!=x["strict"]:raise ValueError("score mismatch")
        x.update(citation_exact=sum(a["citation_exact"] for a in answers),
             numerical=sum(a["correct"] and not a["refused"] for a in answers),
             valid=sum(a["valid"] for a in answers),
             answered=sum(a["valid"] and (a["calculated"] is not None or a["refused"]) for a in answers),
             wins_against_gpt=sum(r["results"][arm]["strict"] and not r["results"]["gpt"]["strict"] for r in rows),
             losses_against_gpt=sum(not r["results"][arm]["strict"] and r["results"]["gpt"]["strict"] for r in rows))
    return scores,rows

def inspect(root):
    p=protocol(root)
    cases=six.public_cases()
    old=six.ten.records(root)
    if set(old)!=set(sorted(cases)[:10]):raise ValueError("ten-case coverage")
    qwen=local_hashes(root,cases)
    runs,stats=six.collect(root)
    public,receipt=ev.read(six.ten.LAB,"validation")
    secret=json.loads((six.ten.LAB/"validation.answers.json").read_bytes())
    scores,rows=grade_all(public,secret,receipt,runs)
    receipts={}
    for k,q in sorted(cases.items()):
        prior=six._prior(root,k,q,old)
        receipts[k]={a:exam.digest([v["receipt"],v["prediction"]]) for a,v in prior.items()}
    if (any(stats["calls"][a]!=len(cases) for a in six.REVIEWERS) or stats["calls"][six.DRAFT]!=len(cases)-len(old)
        or not 0<=sum(stats["usd"].values())<=p["ceiling"]):raise ValueError("cost or receipts")
    summary=dict(protocol=p,packet=six.PACKET,submission=exam.digest(runs),stats=stats,
                 scores=scores,local=qwen,cloud_digest=exam.digest(receipts),rows_digest=exam.digest(rows))
    return summary,runs,rows

def verified(root):
    saved=json.loads(sealed_file(root).read_bytes())
    current,runs,rows=inspect(root)
    if current!=saved:raise ValueError("validation audit mismatch")
    return current,rows

def controls(st,root):
    """The final record is read-only, with no control to repeat paid work."""
    if not sealed_file(root).is_file():
        return six.controls(st,root)
    try:report,rows=verified(root)
    except (ValueError,KeyError,OSError,TypeError,ArithmeticError):
        st.error("驗證紀錄、程式或回執與結算時不同。已停止顯示分數，請核對原有存檔。")
        return
    stats=report["stats"]
    st.markdown("**同一批 150 題的六組結果**")
    st.caption(f"核對了本機答卷及雲端回執。重用 10 筆初稿，新增 {sum(stats['calls'].values())} 次請求，記帳 US$ {sum(stats['usd'].values()):.6f}。")
    st.dataframe([{"組別":ev.ARMS[x["arm"]],"數值及引證均正確 / 150":x["strict"],
                   "數值正確 / 120":x["numerical"],"正確拒答 / 30":x["correct_abstention"],
                   "引證完全相符":x["citation_exact"],"錯誤拒答":x["false_abstention"],
                   "無效或未提交":x["invalid_or_missing"]} for x in report["scores"]],hide_index=True,alt="六組驗證結果")
    st.caption("同一份公開行情供兩個基礎模型作答。工具組驗算 GPT 初稿，兩組 GPT 分別覆核。Winter 按數值及引證表決。這次範圍僅涵蓋數值、出處及資料不足時的處理。")
    with st.expander("逐題查看答案與證據"):
        q=st.selectbox("問題",range(len(rows)),format_func=lambda i:rows[i]["question"],key="ev-six-detail")
        r=rows[q]
        st.caption("參考答案　"+(str(r["reference"])+" "+r["unit"] if r["reference"] is not None else "資料不足")+"　證據 "+", ".join(r["refs"]))
        st.dataframe([{"組別":ev.ARMS[arm],"答卷":(v["prediction"] or {}).get("value"),
               "引證":", ".join((v["prediction"] or {}).get("refs",[])),"通過":v["strict"]}
               for arm,v in r["results"].items()],hide_index=True,alt="答卷與參考答案")
        st.json(six.public_cases()[r["id"]]["evidence"],expanded=False)
