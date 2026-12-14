"""Streamlit view for the append-only Winter data ledger."""
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from zipfile import BadZipFile

from . import evidence_data as data
from . import evidence_data_ndx as ndx


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)


def _download(st, label, value, filename):
    st.download_button(label, _json(value).encode("utf-8"), filename, "application/json",
                       key="data_download_" + filename, on_click="ignore")


def _templates():
    now = datetime.now(UTC).replace(microsecond=0)
    start = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0)
    due = start + timedelta(days=1)
    common = dict(source="REPLACE_PROVIDER", security_id="REPLACE_ISSUE", published_at=now.isoformat())
    window = dict(kind="expectation", window_start=start.isoformat(), due_at=due.isoformat())
    return [
        dict(common, kind="action", event_id="listing_id", action="list", symbol="TICKER", effective_at=now.isoformat()),
        dict(common, kind="action", event_id="index_id", action="index_add", index="NDX", effective_at=start.isoformat()),
        dict(common, kind="financial", accession="FILING_ID", metric="revenue", period_start="2025-01-01",
             period_end="2025-03-31", unit="USD", value=None),
        dict(common, kind="estimate", metric="eps", period_end="2027-03-31", horizon="+1q", unit="USD/share", value=None),
        dict(common, kind="price", session=now.date().isoformat(), open=None, high=None, low=None, close=None,
             volume=None, currency="USD", basis="raw"),
        dict(common, kind="announcement", event_id="notice_id", title="REPLACE_TITLE", level="full",
             text="REPLACE_BODY", full_sha256="REPLACE_SHA256", url="https://example.org/notice"),
        dict(common, **window, target="announcement", event_id="future_notice_id"),
        dict(common, **window, target="price", session=start.date().isoformat()),
    ]


def _import(st, root):
    with st.expander("匯入資料與應到清單"):
        st.caption("上傳 UTF-8 JSON 陣列。只收公開研究資料，請勿上傳金鑰、帳戶或客戶資料。"
                   "先替換範本中的示意值並刪除不用的列。每批一併驗證，重複資料不會覆寫舊版。")
        _download(st, "下載欄位範本", _templates(), "winter-evidence-template.json")
        st.markdown(
            "- 證券以固定的發行識別碼 security_id 區分，改名保留原碼，代號重用另建身份。\n"
            "- 企業事件包括 list、rename、halt、resume、split、dividend、merger、delist、index_add、index_remove。"
            "換股填 successor_id 與 ratio，拆合股 ratio 為一舊股換取的新股數。每股現金填 cash 和 currency。\n"
            "- 財報和修訂以不同 accession 保存。預期值填實際財期、單位及預測期。所有時間須含時區。\n"
            "- 重大公告與未復權日線應到清單要在視窗開始前登記。公告用 source、event_id 配對，"
            "全文須有公開連結和 UTF-8 正文 SHA-256。雜湊僅核對內容一致性，原文是否完整仍要抽查。")
        mode = st.selectbox("資料格式", ["標準證據", "Winter SEC 財務文件", "Winter 盈利預期快照"],
                            key="evidence_data_format")
        if mode != "標準證據":
            sid = st.text_input("已核實的固定發行識別碼", key="evidence_data_fixed_id").strip()
        if mode == "Winter SEC 財務文件":
            st.caption("上傳 Winter 的 official_filing_financials 文件或文件陣列。原始與修訂數字保留各自申報編號。")
        elif mode == "Winter 盈利預期快照":
            periods = st.text_area("對應預測期的實際財期與單位（JSON）", key="evidence_data_periods",
                                   placeholder='{"+1q":{"period_end":"2027-03-31","eps_unit":"USD/share","revenue_unit":"USD"}}')
            st.caption("只匯入已對應財期的當期平均預測，不把過往趨勢欄當作曾經保存的預期。")
        file = st.file_uploader("匯入公開證據", type=["json"], key="evidence_data_json")
        if st.button("驗證並追加版本", disabled=file is None, key="evidence_data_ingest"):
            if file.size > 16 * 1024**2:
                raise ValueError("batch too large")
            rows = json.loads(file.getvalue().decode("utf-8-sig"))
            if mode == "Winter SEC 財務文件":
                rows = [r for doc in (rows if isinstance(rows, list) else [rows]) for r in data.sec_financials(doc, sid)]
            elif mode == "Winter 盈利預期快照":
                rows = data.estimate_rows(rows, sid, json.loads(periods))
            if not isinstance(rows, list) or not 1 <= len(rows) <= 60_000:
                raise ValueError("expected one array of 1 to 60000 items")
            result = data.ingest(root, rows)
            st.success(f"已追加 {result['inserted']} 筆，略過 {result['duplicates']} 筆重複版本。")


def _sources(st, root):
    with st.expander("登記收集時窗"):
        if st.checkbox("查看新聞庫近 30 天的來源及最近成功時間", key="evidence_data_receipts"):
            status = data.source_status(root)
            if status["sources"]:
                st.caption("只列有嘗試紀錄的來源。成功代表收集完整或明確沒有更新，仍需另外核對公告正文。")
                st.dataframe(status["sources"], hide_index=True)
            else:
                st.info("尚未找到可用的公開收集紀錄。")
        st.caption("以香港時間每日 08:00 為界。下一個時窗起，每個來源每日須有一次完整成功或明確無更新的收集紀錄。"
                   "只登記監察標準，沿用 Winter 新聞庫的實際收集紀錄，不會啟動收集器。")
        names = st.text_input("來源 ID，以逗號分隔", placeholder="investat,hkex", key="evidence_data_sources")
        days = st.number_input("連續日數", min_value=1, max_value=120, value=30, key="evidence_data_days")
        sources = [k.strip() for k in names.split(",") if k.strip()]
        if st.button("鎖定未來時窗", key="evidence_data_windows", disabled=not sources):
            if len(sources) > 200:
                raise ValueError("too many sources")
            result = data.register_source_windows(root, sources, int(days))
            st.success(f"已新增 {result['inserted']} 個時窗，先前已鎖定 {result['duplicates']} 個。")


def _review(st, root):
    with st.expander("逐時點查詢與價格把關"):
        st.caption("只列截點前已發佈及已由本帳本接收的版本。事件亦須已生效。盤後補入的舊檔無法改寫早前決策。")
        now = datetime.now(UTC).replace(microsecond=0)
        stamp = st.text_input("查詢截止時間（含時區）", value=now.isoformat(), key="evidence_data_cutoff")
        sid = st.text_input("發行識別碼（留空查看成分及狀態）", key="evidence_data_issue").strip()
        index = st.text_input("指數代碼（可留空）", key="evidence_data_index").strip() or None
        session = st.date_input("待核對交易日", value=now.date(), key="evidence_data_session")
        if st.button("查詢可見版本", key="evidence_data_query"):
            if sid:
                verdict = data.price_gate(root, sid, session.isoformat(), stamp, index=index)
                st.write("價格研究檢查通過" if verdict["eligible"] else "價格使用受限")
                st.caption("至少兩個未復權來源四價相差不超過 10 基點，上市身份和交易狀態須通過。"
                           "本頁按指定交易日之 UTC 日終後 36 小時判斷過時，不用上一交易日價格遞補。")
                st.json(verdict)
                financial = data.fundamentals(root, sid, stamp)
                if financial:
                    st.dataframe(financial, hide_index=True)
                events = data.universe(root, stamp, index=index).get(sid)
                if events:
                    st.json(events)
                versions = data.history(root, stamp, security_id=sid)
                st.caption(f"共有 {len(versions)} 個可見版本，最多顯示最近 20 個。")
                if versions:
                    st.json(versions[-20:], expanded=False)
            else:
                states = data.universe(root, stamp, index=index)
                if not states:
                    st.info("目前未有已生效的證券事件。")
                else:
                    st.dataframe([{k: v for k, v in issue.items() if k != "payouts"} for issue in states.values()],
                                 hide_index=True)
                    _download(st, "匯出身份、成分與退市對價", states, "winter-universe.json")


def _case(st, root):
    reference = ndx.load_reference(root)
    if not reference:
        return
    with st.expander("納斯達克 100 歷史成分與企業事件"):
        sessions = reference["sessions"]
        st.caption(f"{len(sessions)} 個交易日 · {len(reference['episodes'])} 個在列區間 · "
                   f"{reference['member_sessions']:,} 個成分股日。日期依原有交易曆。")
        st.warning("歷史資料經事後核對，沒有逐筆公告時間。此處單獨展示，未用作當時可見的研究證據。"
                   "指數移除日、最後交易日和退市結算需分開核實。")
        day = st.select_slider("成分查詢日", sessions, value="2026-01-16", key="evidence_ndx_day")
        view = ndx.snapshot(reference, day)
        st.write(f"候選成分 {view['total']} 隻，當中 {view['isolated']} 隻因身份待核被隔離，"
                 f"{view['review_count']} 隻需覆核交易邊界。")
        if view["events"]:
            st.dataframe(view["events"], hide_index=True)
        st.dataframe([{"代號": r["code"], "名稱": r["name"], "身份隔離": r["identity_hold"],
                       "覆核原因": r["reason"]} for r in view["members"]], hide_index=True)
        _download(st, "下載當日候選和缺口", view, "winter-ndx-candidates.json")
        st.markdown("**企業事件覆核**")
        st.caption("下載候選清單後，只保留已有原始證據的成分增刪或拆合股，填入發行識別碼、"
                   "公告與生效時間、來源及原文連結。由交易邊界推斷的日期須自行核對。"
                   "未確認資料不得轉入帳本，已補查的舊事件亦只從接收日可見。")
        options = [dict(candidate_id=r["candidate_id"], security_id=None, source=None,
                        published_at=None, effective_at=None, url=r["url"],
                        **({"ratio": r["ratio"]} if "ratio" in r else {}))
                   for r in reference["candidate_events"] if r["action"] in ("index_add", "index_remove", "split")]
        _download(st, "下載待補證的企業事件欄位", options, "winter-ndx-evidence-map.json")
        upload = st.file_uploader("已核實事件的原始證據", type=["json"], key="evidence_data_confirmed")
        if st.button("轉換並追加已核實事件", key="evidence_data_convert", disabled=upload is None):
            if upload.size > 512 * 1024:
                raise ValueError("invalid confirmation batch")
            batch = json.loads(upload.getvalue().decode("utf-8-sig"))
            if not isinstance(batch, list) or not batch:
                raise ValueError("no supplied event")
            confirmation = ndx.confirmed_events(reference, batch)
            result = data.ingest(root, confirmation)
            st.success(f"已追加 {result['inserted']} 份補證。上市身份及可交易狀態仍須獨立核對。")


def _historical(st):
    with st.expander("覆核 2026 年 12 月歷史驗收包"):
        st.caption("只讀原版核對包的股日標記和基點差異，核驗兩個檔案指紋。後補價格保留候選身份，"
                   "本項不重建分鐘行情、不改寫回測。")
        daily = st.file_uploader("Winter-歷史日線核對.zip", type=["zip"], key="evidence_data_daily")
        intraday = st.file_uploader("Winter-盤中資料核對.zip", type=["zip"], key="evidence_data_intraday")
        if st.button("核對兩個驗收包", disabled=daily is None or intraday is None, key="evidence_data_recount"):
            audit = ndx.reproduce(daily.getvalue(), intraday.getvalue())
            result = audit["coverage"]
            st.dataframe([{"口徑": name, "符合": result[k]["met"], "應有": result[k]["due"],
                           "比率 %": result[k]["pct"]} for k, name in
                          (("original", "原驗證期"), ("daily", "修訂驗證期"), ("all_sessions", "含暖身"),
                           ("intraday", "驗證期四價核對"))], hide_index=True)
            st.dataframe(result["gaps"], hide_index=True)
            st.dataframe(audit["cases"], hide_index=True)
            _download(st, "匯出歷史缺口與邊界核對", audit, "winter-history-audit.json")


def _filing_snapshot(st,root):
    with st.expander("美股財報快照與來源核對"):
        from .evidence_feed import filing_snapshot
        st.caption("PtData 轉載的 SEC 申報另行保存。可能存在更新的業績公告，正式預測核對仍需原始申報。")
        ticker=st.text_input("查閱美股代號",value="NVDA",max_chars=12,key="ev_public_filing").strip().upper()
        if st.button("向 PtData 查詢並追加財務版本",key="ev-ptdata"):
            r=filing_snapshot(root,ticker)
            st.success(f"新增 {r['inserted']} 項，重複 {r['duplicates']} 項。")
            if r["partial"]:st.warning("資料不完整，未能確認所有比較期間。")
            if r["newer_notice"]:st.warning("另有較新的 8-K 公告。請核對該公告後再使用。")
        rows=data.history(root,kind="financial",security_id="US."+ticker)
        if rows:
            st.dataframe([{"財期起始":r.get("period_start"),"財期結束":r["period_end"],"項目":r["metric"],
                           "金額或比率":r["value"],"單位":r["unit"],"來源":r["source"],"公開":r["published_at"],
                           "收到":r["received_at"],"申報編號":r["accession"]} for r in rows],hide_index=True,
                         alt="按財期及申報版本列出觀察值")
            filings={r["accession"]:r.get("url","") for r in rows}
            for no,url in list(filings.items())[-4:]:
                if url.startswith("https://www.sec.gov/Archives/edgar/data/"):
                    st.link_button("SEC "+no,url)
        else:st.caption("尚未匯入這個代號的財務版本。")


def render(st, root: Path):
    st.subheader("金融資料與歷史版本")
    st.caption("只按事前登記且已到期的項目計算。未登記或未到期時保留空值。")
    try:
        _filing_snapshot(st,root)
        _import(st, root)
        _sources(st, root)
        report = data.quality_report(root)
        metrics = report["metrics"]
        for col, (key, name) in zip(st.columns(3), (("source", "來源準時"), ("announcement", "公告全文"),
                                                     ("price", "日線到齊"))):
            m = metrics[key]
            col.metric(name, "待觀察" if m["pct"] is None else f"{m['pct']:.2f}%")
            col.caption(f"{m['met'] if m['met'] is not None else '—'} / {m['due']}　目標 ≥ {m['threshold']}%")
        st.caption(f"共 {sum(report['records'].values())} 筆版本及登記，尚有 {report['pending']} 項未到期。"
                   "日線到齊按來源計算，使用前仍須檢查身份、停牌、第二來源及時效。")
        if report["receipt_state"] in {"unavailable", "unreadable"}:
            st.warning("收集紀錄缺失或無法讀取，未能確認準時。")
        if report["gaps"]:
            st.warning(f"有 {len(report['gaps'])} 項缺口，先覆核再交給研究部。")
            st.dataframe(report["gaps"][:100], hide_index=True)
        _download(st, "下載覆蓋及缺口報告", report, "winter-evidence-quality.json")
        _review(st, root)
        _case(st, root)
        _historical(st)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, sqlite3.Error, BadZipFile) as exc:
        line = str(exc).split(":")[0] if isinstance(exc, ValueError) else ""
        where = f"第 {line[4:]} 列" if line.startswith("row ") and line[4:].isdigit() else ""
        st.error(f"{where}資料核對失敗。請檢查欄位、時區、視窗及檔案指紋，再重新提交。")
