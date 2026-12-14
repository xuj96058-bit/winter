"""Read-only review of the supplied NDX research packet. No collection on import."""
from __future__ import annotations

import json
from pathlib import Path
import pandas as pd

from .evidence_repair import digest, CALENDAR_SHA
from .evidence_repair_events import FILENAME, load_events, overlay


PIN = "86ab089d86ee44453884439e7965c3133f3795c174a5146751af06a982ccc779"
FILES = {"actions.json", "minute-sources.json", "per-session.csv", "per-source.csv",
         "observed-5m-research.parquet", "per-source-5m.parquet", "sparse-review-only.parquet"}
LABELS = {"both_agree":"多份分鐘封存逐根吻合", "single_match":"只有一份符合日線",
          "bar_conflict":"日線符合但分時衝突", "ohlc_mismatch":"分鐘齊全但四價差異過大",
          "missing_5m_interval":"至少一個五分鐘時段欠缺或無效",
          "incomplete_minute_series":"各時段有記錄但分鐘不全", "absent":"全日缺失"}


def load(root, *, expected_sha=PIN):
    """Bind every visible count to the local release manifest and session ledger."""
    root = Path(root).resolve()
    folder = root / "data" / "evidence_repair"
    path = folder / "repair-summary.json"
    if not path.is_file():
        return None
    if not path.resolve().is_relative_to(root) or path.is_symlink() or digest(path) != expected_sha:
        raise ValueError("NDX summary differs from release")
    study = json.loads(path.read_bytes())
    if (set(study["outputs"]) != FILES or study["execution_approved"] or study["point_in_time_verified"]
            or study["strategy_replayed"] or study["reference"]["calendar"] != CALENDAR_SHA):
        raise ValueError("unexpected NDX release schema")
    for name, checksum in study["outputs"].items():
        part = folder / name
        if not part.is_file() or part.is_symlink() or digest(part) != checksum:
            raise ValueError("NDX research attachment changed")
    actions = json.loads((folder/"actions.json").read_bytes())
    daily = pd.read_csv(folder/"per-session.csv")
    if (len(daily) != study["total"] or daily.duplicated(["code","date"]).any()
            or daily.status.value_counts().to_dict() != study["statuses"]
            or daily.basis_match.sum() != study["basis_match"] or daily.paired_match.sum() != study["paired_match"]
            or set(daily.status)-set(LABELS) or len(actions["events"]) != study["corporate_events"]):
        raise ValueError("NDX row count or status mismatch")
    return dict(study=study, actions=actions, sessions=daily, folder=folder)


def review_bars(root, *, code=None, day=None, include_single=False):
    """Return the verified research layer only. Never include conflicts or incomplete minutes."""
    packet = load(root)
    if packet is None:
        raise ValueError("research packet absent")
    if type(include_single) is not bool:
        raise ValueError("include_single must be boolean")
    eligible = {"both_agree","single_match"} if include_single else {"both_agree"}
    table = pd.read_parquet(packet["folder"] / "observed-5m-research.parquet")
    selected = table.loc[table.status.isin(eligible)].copy()
    if code is not None:
        selected = selected.loc[selected.code.eq(code)]
    if day is not None:
        selected = selected.loc[selected.date.eq(pd.Timestamp(day))]
    if (selected.duplicated(["date","code","bar_end"]).any() or not selected.valid.all()
            or not selected.observations.eq(5).all() or selected.groupby(["date","code"]).vendor.nunique().gt(1).any()):
        raise ValueError("unusable candidate")
    selected["research_only"] = True
    selected["historical_availability_verified"] = False
    return selected


def _table(st, packet):
    daily = packet["sessions"]
    ticker = st.selectbox("歷史代號", sorted(daily.code.unique()), key="repair-ticker")
    subset = daily[daily.code.eq(ticker)].sort_values("date")
    st.caption(f"{ticker} 原缺 {len(subset)} 日，四價符合 {int(subset.basis_match.sum())} 日，"
               f"逐根符合 {int(subset.paired_match.sum())} 日。")
    rows = subset.assign(status=subset.status.map(LABELS))
    columns = {"date":"交易日", "status":"核對結果", "expected1":"應有分鐘",
               "accepted_sources":"日線符合檔數", "split_reconciled":"拆股單位已核實",
               "sparse_only":"稀疏觀測", "max_bar_bps":"逐根四價最大差異（基點）"}
    st.dataframe(rows[list(columns)].rename(columns=columns), hide_index=True, alt="逐日五分鐘行情證據")
    session = st.selectbox("檢視交易日", list(subset.date), key="repair-session")
    status = subset.loc[subset.date.eq(session),"status"].item()
    if status == "bar_conflict":
        st.warning("至少兩份封存分別符合日線，但逐根比對存在衝突。此日已從研究取用函數排除。")
    elif status == "single_match":
        st.caption("僅一份封存符合日線，預設不納入多份逐根核對的結果。")
    observed = pd.read_csv(packet["folder"] / "per-source.csv")
    detail = observed[observed.code.eq(ticker) & observed.date.eq(session)]
    fields = {"vendor":"封存", "n1":"觀測分鐘", "n5":"五分鐘時段", "complete":"分鐘連續有效",
              "basis_bps":"四價最大差異（基點）", "pass_basis":"日線符合", "reference_multiplier":"參考單位乘數"}
    st.dataframe(detail[list(fields)].rename(columns=fields), hide_index=True, alt="同一天的不同封存")
    if detail.pass_basis.any():
        bars = pd.read_parquet(packet["folder"] / "per-source-5m.parquet")
        pick = bars[bars.code.eq(ticker) & bars.date.eq(pd.Timestamp(session))].sort_values(["bar_end","vendor"])
        st.caption("顯示實際觀測值。若多份封存有分歧，請先核對價格單位和原始逐筆資料。")
        st.dataframe(pick[["bar_end","vendor","open","high","low","close","volume","observations"]],
                     hide_index=True, alt="符合日線的分時原值")
    st.download_button("匯出逐日缺口記錄", (packet["folder"] / "per-session.csv").read_bytes(),
                       "winter-ndx-session-checks.csv", "text/csv", key="repair-download", on_click="ignore")


def _events(st, evidence):
    labels = {"merger":"合併", "consolidation":"合股及退還資本", "spinoff":"分拆",
              "identity_review":"存託股身份待核", "split":"拆股"}
    rows = []
    for event in evidence["events"]:
        rows.append({"代號":event["symbol"], "事件":labels[event["action"]],
                     "最後交易日":event.get("last_trade"),"全天暫停":event.get("halted_session"),
                     "正式停牌":event.get("suspension"),"交易生效":event.get("session",event.get("first_session")),
                     "每股現金（美元）":event.get("cash_usd"),"股數比例":event.get("new_shares",event.get("ratio")),
                     "原文":event["url"]})
    st.dataframe(rows, hide_index=True, column_config={"原文":st.column_config.LinkColumn("原文", display_text="查看")},
                 alt="交易所與申報文件核對", key="repair-actions")
    st.caption("分拆比例按每股母公司可獲新股計。ANSS 的新股為 SNPS。TRI 同時有現金與合股。"
               "AZN 仍隔離，WBD 及 SNDK 事件在驗證期之後。公告修訂版未必在最初發佈時已可取得。")
    halts = evidence["slot_gaps"]
    st.markdown("**缺少完整時段的當日停牌查核**")
    text = {"reported":"查得停牌開始", "no_start_found":"當日清單未見新停牌",
            "empty_feed":"無資料", "not_observed":"尚未核對"}
    st.dataframe([{"日期":r["session"],"代號":r["symbol"],"交易所當日紀錄數":r.get("count"),
                   "查核":text[r["state"]],"當日清單":r.get("url")} for r in halts], hide_index=True,
                 column_config={"當日清單":st.column_config.LinkColumn("交易所", display_text="查看")},
                 alt="缺少完整時段的停牌清單")
    st.caption("Nasdaq RSS 只列指定日期開始的停牌。沒有新記錄仍可能是延續停牌、資料中斷或沒有成交。")


def _event_review(st, root):
    review = load_events(root)
    if review is None:
        st.caption("尚未安裝歷史成分事件對照表。")
        return
    counts, sources = review["summary"], review["documents"]
    states = {"conflict":"日期衝突", "unresolved":"指數日期待查", "match":"日期相符"}
    actions = {"index_add":"加入 NDX", "index_remove":"移出 NDX", "last_trade":"最後交易",
               "regular_way_start":"正常交易開始", "split":"合股及退還資本"}
    st.write(f"共 {counts['total']} 項。"
             f"原日期相符 {counts['by_status']['match']} 項，衝突 {counts['by_status']['conflict']} 項，"
             f"仍缺指數生效證據 {counts['by_status']['unresolved']} 項。")
    st.caption(f"Nasdaq 公告列明 {counts['releases_with_minutes']} 項的發佈時間，精確至分鐘。"
               "交易所告示只保留告示日期。SEC 接收時刻及事後指數回顧均不當作原公告時間。")
    selected = st.selectbox("對照範圍", ["需複核", "全部", *states.values()], key="repair-event-filter")
    grid = []
    for row in review["rows"]:
        state = states[row["status"]]
        if selected not in ("全部", state) and (selected != "需複核" or row["status"] == "match"):
            continue
        primary = sources.get(row["primary"], {})
        filing = sources.get("sec_"+row["symbol"], {})
        alert = sources.get("exchange_"+row["symbol"], {})
        grid.append({"代號":row["symbol"], "事件":actions[row["action"]], "狀態":state,
                     "原日期":row["candidate_date"], "來源日期":row["source_date"],
                     "指數公告時間（美東）":primary.get("published_et"), "直接證據":primary.get("url"),
                     "相關交易所告示":alert.get("url"), "相關申報":filing.get("url"),
                     "SEC 接收時刻（原頁）":filing.get("accepted_as_displayed"), "接收記錄":filing.get("index_url")})
    st.dataframe(pd.DataFrame(grid), hide_index=True, alt="原始候選與官方日期比較",
                 column_config={k:st.column_config.LinkColumn(k, display_text="查看")
                                for k in ("直接證據","相關交易所告示","相關申報","接收記錄")})
    st.markdown("**影響研究名單的日期**")
    st.write("ANSS 在 2025 年 7 月 16 日最後交易，17 日因收購停止交易，18 日交易所正式停牌，"
             "28 日才移出指數。7 月 18 至 25 日新增的 6 個指數股日沒有可交易的 ANSS。")
    st.write("SOLS 在 2025 年 10 月 20 日加入指數，當時只有發行前交易代號 SOLSV。"
             "10 月 30 日才開始以 SOLS 正常交易。11 月 10 日移出，11 月 7 日仍屬成分股。"
             "兩段分別增加 8 日及 1 日。")
    st.markdown(f"[Nasdaq 年度回顧第 3 頁]({sources['report_2025']['url']}#page=3) · "
                f"[ANSS 移出公告]({sources['wire_3118236']['url']}) · "
                f"[SOLSV 交易安排]({sources['exchange_SOLS']['url']})")
    selected_day = st.selectbox("查看受影響的交易日", [x["session"] for x in review["differences"]],
                                key="repair-event-session")
    view = overlay(root, selected_day)
    revised = next(r for r in view["members"] if r["corrected"])
    label = {"when_issued_only":"只見發行前代號 SOLSV", "post_last_trade":"已過最後交易日"}
    st.caption(f"原名單 {view['reference_total']} 隻，研究名單 {view['total']} 隻。"
               f"增加 {revised['code']}，{label.get(revised.get('market_state'), '正常交易期，成交條件未驗證')}。")
    st.info("VSNT 的加入與移出、HONA 加入及 EA 移出仍保留原候選日期並標為待查。"
            "發行前交易、轉為正常交易、收購及停牌日期均不能單獨證明指數日期。")
    st.caption("研究對照表收錄於 " + review["reviewed_at"] + "。原始名單、行情及逐時點帳本維持不變。"
               "公告和 SEC 的雜湊只覆蓋指定文字段落，交易所告示與報告核對原檔。")
    st.download_button("匯出事件、來源及受影響交易日", json.dumps(review, sort_keys=True, indent=2).encode(),
                       FILENAME, "application/json", key="repair-events-download", on_click="ignore")


def render(st, root):
    """A self-contained section for the Winter evidence hub."""
    st.subheader("歷史盤中缺口與企業事件")
    try:
        packet = load(root)
        if not packet:
            st.info("本機未安裝盤中核對包。原有歷史回測維持不變。")
            return
        study = packet["study"]
        st.caption("2025-08-15 至 2026-09-18 · 21 隻證券。每個股日即一隻證券的一個交易日。"
                   "同一股日內不拼接不同來源，不以日線插補。")
        for col,(key,name) in zip(st.columns(4), (("total","原缺股日"),("complete","全分鐘連續"),
                                                  ("basis_match","日線四價符合"),("paired_match","多份逐根符合"))):
            col.metric(name, f"{study[key]:,}", border=True)
        st.write(f"日線四價符合的 {study['basis_match']:,} 日內，{study['direct']:,} 日直接通過，"
                 f"{study['split_reconciled']} 日在核清 SNDK 拆股單位後通過。"
                 f"尚有 {study['remaining_basis']:,} 日未達這一條件。")
        st.caption(f"每個正規交易分鐘均須有有效觀測，四價差異各不超過 {study['max_basis_points']} 基點。"
                   "逐根核對亦要求不同封存的每個五分鐘時段符合相同門檻。")
        st.warning("資料只供研究。多份封存可能共用上游，未核實收市競價、可成交量及當時可見版本。"
                   "研究候選沒有寫回正式行情。")
        with st.expander("逐日核對與實際觀測"):
            _table(st, packet)
        with st.expander("停牌、合併與證券單位"):
            _events(st, packet["actions"])
        with st.expander("歷史成分公告、日期衝突與研究名單"):
            try:
                _event_review(st, root)
            except (OSError, ValueError, KeyError, TypeError, OverflowError):
                st.error("事件對照表的來源、收錄時間或指紋未通過核對。已停止顯示研究名單。")
        with st.expander("覆核範圍與資料出處"):
            st.write(f"舊版 {study['previous_review']} 個候選中，{study['previous_and_current']} 個符合本次標準。"
                     f"本次另有 {study['new_vs_previous']} 個新候選。另列 {study['sparse_only']} 日稀疏觀測，"
                     "這些日期每個五分鐘時段均有成交紀錄，尚缺部分分鐘，沒有計入通過數。")
            st.dataframe([{"狀態":LABELS[k],"股日":n} for k,n in study["statuses"].items()],
                         hide_index=True, alt="盤中缺口分層")
            st.markdown("[Syncster](https://huggingface.co/datasets/syncster-data/historical-market-data) · "
                        "[Liangzhi-Li](https://huggingface.co/datasets/Liangzhi-Li/quant-papers-vs-baselines-data) · "
                        "[Finnhub 研究封存](https://huggingface.co/datasets/mito0o852/OHLCV-1m)")
            st.download_button("匯出來源與雜湊", (packet["folder"]/"minute-sources.json").read_bytes(),
                               "winter-ndx-sources.json", "application/json", key="repair-provenance", on_click="ignore")
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        st.error("盤中核對包遺失、格式不符或檔案指紋改變，已停止載入。")
