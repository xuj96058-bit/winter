"""Explicit budget, scope and source controls. No key is read from other departments."""
from __future__ import annotations

import json
import os
from pathlib import Path

import streamlit as st

from .. import chan_data
from ..lab_data_sources import _write
from ..strategy_rsi import mandate, sources
from . import controller, data, funding, planner, samples, store
from .ui import hk, _spend


@st.cache_data(ttl=300,max_entries=4,show_spinner=False)
def _pools(version):
    return data.pools()


def inventory():
    tab=st.segmented_control("資料管理",["行情來源","樣本使用","研究筆記"],default="行情來源",required=True,key="cr_inv")
    if tab=="研究筆記":
        st.subheader("允許閱讀的研究摘要",anchor=False)
        st.caption("只分析你加入這裡的文字。會提取價格與量能概念用於選題；原始筆記不交給雲端，不執行文內指令。")
        with st.form("cr_reading",clear_on_submit=True):
            title=st.text_input("標題或出處",max_chars=100)
            text=st.text_area("獲准研究的文字",max_chars=5000,height=170)
            if st.form_submit_button("加入本機研究筆記",icon=":material/library_add:"):
                planner.approve(title,text)
                st.success("已加入，在後續規劃檢索。")
        with store.connect() as db:
            notes=planner.readings(db)
        for r in notes:
            with st.container(border=True):
                st.text(r["title"])
                tags=planner._tags(r["title"]+" "+r["body"])
                st.caption("匹配概念　"+("、".join(planner.FEATURES[k] for k in tags) or "尚未匹配可用特徵"))
                st.text(r["body"][:500])
                if st.button("撤下筆記",key="cr_note_off_"+r["id"]):
                    with store.connect(True) as db:
                        db.execute("UPDATE cr_notes SET active=0 WHERE id=?",(r["id"],))
                        db.execute("""UPDATE cr_topics SET status='retired',reason='原始筆記已撤下。'
                                    WHERE run IS NULL AND json_extract(plan,'$.reading')=?""",(r["id"],))
                    st.rerun()
        return
    rows=samples.snapshot()
    if tab=="樣本使用":
        st.caption("同一股票及日期跨來源核對。只有股票不同，屬橫截面測試；時間獨立性另計。歷史開發、舊驗證與封存用途會分開記錄。")
        if not rows:
            st.info("暫無已登記的用途。")
            return
        values=sorted(set(x["symbol"] for x in rows))
        symbols=st.multiselect("篩選股票",values,key="cr_filter_symbols")
        chosen=[r for r in rows if not symbols or r["symbol"] in symbols]
        names={"train":"開發","validation":"驗證","final":"已開封","witness":"留出股票","forward":"前瞻觀察",
               "explored":"手動探索","old_train":"多週期開發","old_validation":"多週期驗證","old_final":"多週期已開封",
               "lab_train":"實驗室開發","lab_final":"實驗室已開封","lab_validation":"實驗室驗證","lab_explored":"實驗室探索"}
        st.dataframe([{"股票":r["symbol"],"開始":r["lo"],"結束":r["hi"],
                       "用途":("預留 · " if r["role"].startswith("reserved_") else "")+names.get(r["role"].removeprefix("reserved_"),r["role"]),
                       "研究":r["run"][-8:]} for r in chosen],hide_index=True,alt="按股票、日期和用途的全局使用登記")
        st.download_button("下載登記",store.encode(chosen),"winter-us-samples.json","application/json",on_click="ignore")
        return
    st.subheader("美股研究資料",anchor=False)
    st.caption("按已批准來源、歷史覆蓋與日期選取，沒有按回報挑股票。每次開始時重新檢查資料版本與持有樣本。")
    pool=_pools(data.catalog_id())
    if pool:
        st.dataframe([{"開始":a,"結束":b,"符合覆蓋條件":len(names),"排除既有用途後":len(set(names)-data._blocked(rows,a,b))}
                      for a,b,names in pool],hide_index=True,alt="金融數據中心時段與初選可用股票數")
        st.caption(data.HUB_NOTE)
        st.caption("供應商警告或超過 3% 日期有收盤差異會排除。需有 97% 五分鐘覆蓋，實際資格以逐檔核實為準。")
    else:
        st.info("本機沒有符合條件的金融數據中心快照，仍可核對核准 CSV 和學術資料。")
    with st.expander("學術行情和核准 CSV",key="cr_feed_details"):
        st.text(f"HF / IEX 有 {len(sources.catalog()['files']):,} 個代號，已快取 {len(sources.available())} 個。")
        st.caption(sources.NOTICE)
        st.link_button("查看 HF Data Library 使用條款",sources.TERMS[0])
        st.text("可放入本機專用資料夾，或在此加入已獲准的美股一分鐘或五分鐘 CSV。每個檔案只放一隻股票，以美東開盤時間標記。")
        st.code(str(data.inbox()),language=None)
        st.code("symbol,timestamp,open,high,low,close,volume",language=None)
        st.caption("以股票代號命名，例如 MSFT.csv。現有代號會保留，更新須在專用資料夾管理。")
        files=st.file_uploader("加入行情檔案",type=["csv"],accept_multiple_files=True,key="cr_uploads")
        if files and st.button("核對並加入本機來源",key="cr_import_csv"):
            if len(files)>16:
                raise ValueError("每次最多加入 16 個檔案。")
            checked={}
            for f in files:
                s=chan_data._symbol(Path(f.name).stem)
                if s in checked or (data.inbox()/(s+".csv")).exists():
                    raise ValueError("已有同名代號，沒有覆寫。")
                raw=f.getvalue()
                chan_data.from_csv(raw,s)
                checked[s]=raw
            for sym,raw in checked.items():
                _write(data.inbox()/(sym+".csv"),raw)
            st.success(f"已核實 {len(checked)} 個檔案的基本格式。")
    with store.connect() as db:
        audits=[dict(r) for r in db.execute("SELECT * FROM cr_data ORDER BY at DESC LIMIT 60")]
        traffic=[dict(r) for r in db.execute("SELECT day,symbol,bytes,outcome FROM cr_transfers ORDER BY id DESC LIMIT 60")]
    if audits:
        with st.expander("逐檔核對紀錄",key="cr_audits"):
            st.dataframe([{"時間":hk(r["at"]),"結果":r["status"],**json.loads(r["metadata"])} for r in audits],hide_index=True,alt="最近行情核對")
    if traffic:
        st.dataframe(traffic,hide_index=True,alt="公開行情下載額度使用情況")


def configure():
    from early_winter.workbench.research_api import RATES
    s=store.status()
    cfg=s["config"]
    if message:=st.session_state.pop("cr_saved",""):
        st.success(message)
    st.subheader("長期研究使命",anchor=False)
    st.caption("範圍固定為美股常規時段、多頭、無槓桿、共用現金。不會操作券商或模擬帳戶。")
    with st.form("cr_mission_"+str(s["revision"])):
        name=st.text_area("研究目標",cfg["goal"],max_chars=500,height=98)
        cols=st.columns(2)
        objective=cols[0].selectbox("評估目標",list(mandate.OBJECTIVES),index=list(mandate.OBJECTIVES).index(cfg["objective"]),
                                    format_func=mandate.OBJECTIVES.get)
        dd=cols[1].number_input("最大回撤門檻（%）",1.,30.,float(cfg["max_dd"]),step=.5)
        rounds=cols[0].number_input("每題版本上限",8,12,cfg["rounds"])
        cols[0].caption("按選題評分分配 8、10 或 12 版，最高不超過你的上限。先做兩版對照。")
        gap=cols[1].number_input("兩題之間至少相隔（分鐘）",1,1440,cfg["min_gap"])
        disk=cols[0].number_input("最少保留磁碟空間（GiB）",2,100,cfg["disk_gb"])
        net=cols[1].number_input("每日公開行情下載上限（MiB）",16,512,cfg["network_mb"])
        network=st.checkbox("允許自動匿名下載固定版本 HF / IEX 資料，僅作學術研究",value=cfg["network"])
        st.markdown("**自主數學研究**")
        science=st.checkbox("讓 Winter 選擇、組合、驗算及改寫公式",value=cfg["science"],key="cr_science")
        external=st.checkbox("使用本機已核對版本的外部因子庫",value=cfg["zoo_enabled"],key="cr_zoo")
        reading=st.checkbox("研究時自動檢索公開論文與開放期刊",value=cfg["paper_search"],key="cr_papers")
        st.caption("只使用 Crossref、Europe PMC、PMC 公開檔案及 arXiv。每日最多 12 次請求，按香港日計。"
                   "只發送固定主題、公開年份區間和文獻編號，不傳送持倉、筆記或研究目標。")
        st.caption("本機可編寫受限公式並自主測試。OpenAI 參與策略寫碼需另行授權，沿用原有開支上限。")
        if st.form_submit_button("儲存長期研究設定",type="primary",key="cr_save"):
            store.configure({**cfg,"goal":name,"objective":objective,"max_dd":dd,"rounds":rounds,
                             "min_gap":gap,"disk_gb":disk,"network_mb":net,"network":network,
                             "science":science,"paper_search":reading,"zoo_enabled":external},expected=s["revision"])
            st.session_state["cr_saved"]="已儲存。研究目標和風險將在下一題採用。"
            st.rerun()
    st.subheader("A3 獨立授權",anchor=False)
    _spend(funding.summary())
    st.caption("本機整理和回測不收模型費用。單題仍受 Winter 現有上限限制。已發出的請求可能需要結算，逾時或用量不明不會自動重送。")
    if s["grant_id"]:
        st.success("已獨立授權 A3 背景研究，直到撤銷。使用 "+cfg["model"]+"。")
        if st.button("撤銷 A3 付費授權並停止研究",key="cr_revoke",icon=":material/lock:"):
            funding.revoke()
            controller.ensure()
            st.rerun()
        with st.form("cr_lower_budget"):
            low=st.number_input("調低日限（美元）",.1,float(cfg["daily"]),float(cfg["daily"]),step=.1)
            new=st.number_input("調低月限（美元）",.1,float(cfg["monthly"]),float(cfg["monthly"]),step=.1)
            if st.form_submit_button("立即調低上限"):
                store.configure({**cfg,"daily":low,"monthly":new},expected=s["revision"])
                st.rerun()
    else:
        st.info("目前只用本機計算，未授權 A3 長期使用付費模型。")
    if s["intent"]=="off" and not s["current"]:
        with st.expander("設定或更新 OpenAI 長期研究授權",key="cr_cloud_section"):
            st.caption("金鑰僅用於本機 A3 美股長期研究，以 Windows 使用者保護加密。與 macro、單題 C 模式分開。")
            st.text("只傳送研究目標、策略程式、開發統計和失敗分析。原始行情、筆記全文、驗證及最終表現不送給模型。")
            with st.form("cr_cloud_setup",clear_on_submit=True):
                model=st.selectbox("長期研究模型",list(RATES),index=list(RATES).index(cfg["model"]))
                key=st.text_input("OpenAI API Key",type="password",max_chars=4096,autocomplete="off",key="cr_private")
                a,b=st.columns(2)
                daily=a.number_input("A3 每日上限（美元）",.1,5.,float(cfg["daily"]),step=.1)
                month=b.number_input("A3 每月上限（美元）",.1,150.,float(cfg["monthly"]),step=1.)
                confirmed=st.checkbox("授權 A3 在這台電腦持續使用付費模型，直到我撤銷。此授權不包括交易。")
                if st.form_submit_button("確認並儲存 A3 專用授權",key="cr_grant"):
                    funding.grant({**cfg,"model":model,"daily":daily,"monthly":month},key.strip(),confirmed=confirmed)
                    st.session_state["cr_saved"]="已保存獨立授權，目前尚未啟動研究。"
                    st.rerun()
    else:
        st.caption("啟用模型或提升上限前，請先停止長期研究。")
    st.subheader("背景恢復",anchor=False)
    st.caption("關閉網頁仍會運行。重新啟動 Winter 會接續原本正在運行的研究。已停止或已暫停的任務不會自動重開。")
    if os.name=="nt" and os.environ.get("WINTER_ISOLATED_TEST")!="1":
        enabled=controller.login_enabled()
        st.caption("Windows 登入自動恢復　"+("已開啟" if enabled else "未開啟"))
        if st.button("停用 Windows 登入恢復" if enabled else "允許登入 Windows 後恢復已啟動的研究",key="cr_login"):
            controller.set_login(not enabled,confirmed=True)
            st.rerun()
