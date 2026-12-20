"""Display development coverage before the account table and offer one integrity-checked local HTML snapshot."""
from __future__ import annotations
import hashlib
import streamlit as st
import runtime

REPORT_HASH="b0e339e87df1db3168ebf4b01455fc908eabcbf1727d946d800e82b54eb5fa61"
SIZE=6270727
# The snapshot's source fingerprint must match before quoting any fixed coverage count.
OBSERVED={
    "primary":("8416e88a5ab321e34cbe44226fb5e15fbaf8d1c3db66f59869659cb98c983d39",154,0,171822,171815,134104,134099),
    "daily":("69b6d62d3578be5b464215eb42aeacad4145dbc09324b09901092dbfeada5698",154,0,64154,64148,51393,51392),
    "legacy":("700eaf1ed467ffb18c7cfe0e79698f75a5d1214f3a2653f1a9f638678ded4bba",154,0,88792,88791,51415,51414),
    "early":("644ddbc26677e988f446e31b860688d4b5b84b83d7359f90390324e4158e31a5",154,63,160812,107422,123272,84532),
}

def report_bytes():
    root=runtime.storage_root().resolve()
    path=root/"data"/"strategy_rsi"/"phase11_report"/"review.html"
    if path.resolve()!=path or not path.is_file() or path.stat().st_size!=SIZE:
        raise ValueError("找不到經核對的本機報告。")
    with path.open("rb") as f:
        data=f.read(SIZE+1)
    if len(data)!=SIZE or hashlib.sha256(data).hexdigest()!=REPORT_HASH:
        raise ValueError("本機報告的指紋與存證不符。")
    return data

def download():
    try:
        data=report_bytes()
    except (OSError,ValueError):
        st.caption("離線報告未通過核對。仍可查閱已完成的組合研究。")
        return
    st.download_button("下載四期互動回測報告",data=data,file_name="Winter-Phase11-研究驗收.html",
                       mime="text/html",key="p11_download_verified",on_click="ignore")
    st.caption("封存版包含 224 條原帳與 104 條補查。可在瀏覽器離線開啟。以後重跑的帳戶另見研究紀錄。")

def coverage(doc):
    if doc.get("state")!="completed" or doc.get("execution_authorized") is not False:
        return
    primary=doc.get("kind")=="portfolio_research"
    link=doc.get("signature" if primary else "source_hash")
    row=OBSERVED.get(doc.get("window"))
    if row and row[0]==link:
        _,keys,missing,total,valid,n,usable=row
        if primary:
            given=doc["original"]
            if (given["member_rows"],given["priced_member_rows"],given["requested_symbols"])!=(total,valid,keys):
                raise ValueError("成員日及行情統計與封存研究不同。")
        note=(f"評估期有 {usable:,} / {n:,} 個成員股票日通過價量檢查（{usable/n:.2%}）。"
              f"連同訓練期，共缺少 {total-valid:,} / {total:,} 個成員股票日。")
        if missing:
            st.warning(f"行情缺口會影響選股。{keys} 個歷史代號中，{missing} 個在本窗全期沒有日線。"+note+
                       "缺價股票無法入選，結果可能有倖存者偏差。")
        else:
            st.caption(note+"成員變動後的缺價與待交收權益另在清算紀錄核對。")
    elif primary and "original" in doc:
        meta=doc["original"]
        if meta.get("missing_member_prices"):
            st.warning(f"訓練與評估期間有 {meta['missing_member_prices']:,} / {meta['member_rows']:,} 個成員股票日缺少可用價量，選股覆蓋並不完整。")
