"""Unified evidence browser, manual free-only supplement and guidance review."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import streamlit as st

from . import client, finance_tools, guidance_review, supplement, unified

HEAD = {
    "section": "範圍", "label": "資料", "provider": "來源", "rows": "紀錄", "symbols": "代號數",
    "start": "起始日", "end": "最新日期", "as_of": "最近入庫", "key": "查詢代碼", "credits": "補查點數",
    "note": "口徑與限制", "symbol": "代號", "day": "資料日期", "status": "狀態", "preview": "最新一筆摘要",
    "received_at": "本機取得", "basis": "口徑", "excerpt": "摘錄", "title": "標題", "url": "原文",
    "period": "期間", "short_shares": "沽空股數", "shares": "股數", "annual_bps": "年化基點",
    "eps_usd": "預期 EPS（美元）", "actual_eps_usd": "實際 EPS（美元）", "metric": "指標",
    "actual": "實績", "unit": "單位", "quote": "原文", "low": "下限", "high": "上限", "weight": "權重",
    "evidence_id": "證據指紋", "holding": "持倉", "published_at": "發布時間", "analysts": "分析師數",
    "recorded_at": "登錄時間", "source_basis": "原口徑", "accession": "申報編號",
}
RELATED = {
    "ratings_consensus": ("analyst_ratings", "yahoo_estimates"),
    "short_interest": ("off_exchange","borrow"), "ats_weekly": ("off_exchange",),
    "hk_fulltext": ("hk_announcements",), "transcript": ("earnings","news"),
    "fund_letters": ("news",),
}


def _grid(rows, tr, alt, fields=None):
    if not rows:
        st.info(tr("這個代號及時間暫無紀錄。", "No matching observations."))
        return
    if fields is None:
        fields = list(dict.fromkeys(k for row in rows for k in row))
        lead = ["day","symbol","title","status","provider","received_at","period","metric"]
        fields = [k for k in lead if k in fields] + [k for k in fields if k not in lead]
    data = [{k: row.get(k) for k in fields} for row in rows]
    config = {k: tr(HEAD.get(k,k), k.replace("_", " ").capitalize()) for k in fields}
    if "url" in fields:
        config["url"] = st.column_config.LinkColumn(tr("來源", "Source"), display_text=tr("原文", "Open"))
    st.dataframe(data, column_config=config, hide_index=True, height=min(465, 40 + 35*len(rows)), alt=alt)


def _directory(tr):
    rows = unified.directory()
    active = sum(r["rows"] > 0 for r in rows)
    with st.container(horizontal=True):
        st.metric(tr("已收錄的資料項", "Populated sources"), f"{active} / {len(rows)}")
        st.metric(tr("數據中心原有表格", "Core tables"), sum(r["section"]=="金融數據中心" for r in rows))
        st.metric(tr("待補的外部資料項", "External gaps"),
                  sum(r["status"]=="可按需補查" for r in rows))
    st.caption(tr("這裡只讀本機。不同表格可能重疊。各行日期可指交易日、報告期或取得日，滑到右方查看口徑。",
                  "Local only. Tables may overlap. Check each source for the date basis."))
    with st.container(horizontal=True, vertical_alignment="bottom"):
        section = st.selectbox(tr("範圍", "Group"), ["全部","本機研究資料","金融數據中心","Firecrawl 快照"],
                               key="mh_scope")
        text = st.text_input(tr("搜尋資料及供應商", "Find a source"), placeholder="FINRA / EPS / 13F",
                             key="mh_filter", max_chars=60).strip().casefold()
    selected = [r for r in rows if (section=="全部" or section==r["section"]) and
                text in " ".join(r[k] for k in ("key","label","provider","note")).casefold()]
    _grid(selected, tr, "Winter source coverage", ("label","status","provider","rows","symbols","start","end",
                                                 "as_of","credits","key","note"))
    st.caption(tr("讀取已保存的紀錄一律 0 點。「補查點數」按每次外部查詢列示。數據中心原有表格可在「資料查詢」設定進階篩選。",
                  "Reading snapshots is free. Prices apply only to new external lookups. Search has advanced core filters."))


def _symbol(widget, tr, default="NVDA"):
    value = st.text_input(tr("股票代號", "Ticker"), default, max_chars=16, key=widget,
                          help="NVDA · 0700.HK · QQQ")
    return unified.ticker(value)


def _snapshot(obj, tr):
    st.caption(f'{obj["symbol"]} · {obj["provider"]} · {obj["received_at"]} · {obj["id"][:12]}')
    st.caption(tr("外部文字只供研究，請核對發言人、公司及日期。", "Verify the issuer, speaker and publication date."))
    data = obj["data"]
    if isinstance(data,dict) and obj["key"]=="ratings_consensus":
        st.write(tr("共識評級", "Consensus"), str(data.get("consensus_rating","—")),
                 tr("共識目標價","Target"), str(data.get("consensus_price_target","—")))
    for group in ("records","items","data","results","rows","theses","venues","positions","weeks","hits"):
        series = data.get(group) if isinstance(data,dict) else data
        if isinstance(series,list) and series and all(isinstance(r,dict) for r in series[:100]):
            cells = [{k:v for k,v in row.items() if isinstance(v,(str,float,int,bool))}
                     for row in series[:100]]
            if any(cells):
                st.caption(tr("首 100 筆以內，欄位沿用供應商名稱。請核對報告期。",
                              "Up to 100 rows. Verify the reporting period."))
                # Remote fields are plain text. Do not render provider-supplied links or HTML.
                st.dataframe([{k:str(v) for k,v in row.items()} for row in cells],
                             hide_index=True,alt="Provider observations")
            break
    if obj["key"] == "transcript" and isinstance(data, dict) and isinstance(data.get("transcript"), str):
        st.text(data["transcript"])
        data = {k:v for k,v in data.items() if k!="transcript"}
    with st.expander(tr("核對供應商欄位與來源","Inspect provider fields and provenance")):
        st.json(data, expanded=1)


def _institution(symbol,day,tr):
    st.markdown(tr("**本機 13F 持倉對照**","**Compare local 13F filings**"))
    st.caption(tr("可直接查本機持倉，無須先取得投資信。請自行核實投資信與申報機構的關係。持倉不代表買賣時間或原因。",
                  "No letter required. Verify the filing manager independently. Positions cannot identify trade timing or motives."))
    with st.form("mh_13f_link"):
        cik = st.text_input(tr("申報機構 CIK","Manager CIK"), placeholder="0001067983",max_chars=10)
        if st.form_submit_button(tr("按代號及機構核對","Look up manager and security")):
            check = unified.institution(symbol,cik.strip(),day.isoformat())
            st.text(f'{check["manager"]} · {check["cik"]} · {check["cusip"]} · {check["mapping_day"]}')
            st.caption(tr("按當前證券對照查找歷史申報。修訂、期權及多個申報明細分列，請勿直接加總。",
                          "Current security mapping. Amendments, options and multiple line items are kept separate."))
            _detail(check["holdings"],tr)


def _detail(r, tr):
    rows = r["rows"]
    if not rows:
        st.info(tr("截至所選時間未收錄相符資料，這不代表沒有發生相關事件。",
                   "No records by this cutoff. This does not establish that nothing happened."))
        return
    st.caption(f'{r["cutoff"]} · {len(rows)}'+ ("+" if r["truncated"] else "") + " · " + r["id"][:16])
    if rows[0].get("basis"):
        st.caption(rows[0]["basis"])
    _grid(rows, tr, "Research observations")
    if r["table"] in supplement.KEYS:
        from runtime import storage_root
        pos = st.selectbox(tr("查看本機快照", "Open a snapshot"),range(len(rows)),
                           format_func=lambda i: rows[i]["day"]+" · "+rows[i]["options"],key="mh_evid_pick")
        _snapshot(supplement.load(storage_root(),rows[pos]["evidence_id"]),tr)
    else:
        with st.expander(tr("逐筆核對來源與完整欄位", "Inspect full records and provenance")):
            st.json(r, expanded=1)


def _explore(tr):
    st.caption(tr("先查看一隻股票的各類資料，再按來源追查。這一頁永遠不調用 Firecrawl。",
                  "View one ticker across sources, then inspect details. This page never calls Firecrawl."))
    with st.container(horizontal=True, vertical_alignment="bottom"):
        symbol = _symbol("mh_unified_symbol",tr)
        day = st.date_input(tr("截至日期（UTC）","Cutoff (UTC)"), value=datetime.now(UTC).date(),
                            max_value=datetime.now(UTC).date(),key="mh_unified_day")
    opts = {"research_overview": "研究總覽", **{k:v for k,v in unified.CORE.items()
            if not symbol.endswith(".HK") or k=="price_sources"},
            **{k:v for k,v in unified.KEYS.items() if unified.supports(k,symbol)}}
    key = st.selectbox(tr("研究資料", "Research data"), list(opts),
                       format_func=lambda k: tr(opts[k],k.replace("_"," ")),key="mh_unified_key")
    if key == "fund_letters":
        _institution(symbol,day,tr)
        st.markdown(tr("**已收錄的基金投資信**","**Saved fund letters**"))
    params = dict(symbol=symbol,cutoff=day.isoformat(),limit=200 if key=="qqq_holdings" else 50)
    if key=="fundamentals":
        params.update(quarters=1,metric="revenue")
    if key in unified.SEARCHABLE:
        term = st.text_input(tr("在已收錄文字中搜尋（選填）","Search saved text (optional)"),
                             max_chars=80,key="mh_term_"+key).strip()
        if term:
            params["keyword"] = term
        st.caption(tr("新聞與公告只搜尋本機標題和摘錄。外部快照搜尋最近 40 份，每份列出第一處命中。",
                      "Search local headlines and excerpts or the last 40 snapshots. First match per document."))
    marker = (symbol, day, key, params.get("keyword"))
    if st.button(tr("讀取本機", "Read local data"),type="primary", key="mh_unified_read"):
        st.session_state.pop("mh_unified_result",None)
        with st.spinner(tr("核對來源及截止時間…","Checking source dates…")):
            st.session_state["mh_unified_result"] = marker, client.query(key,**params)
    saved = st.session_state.get("mh_unified_result")
    if not saved or marker != saved[0]:
        st.caption(tr("研究助手也可輸入「數據中心 NVDA 研究總覽」或「數據中心 2252.HK 公告」。",
                      "Try “market hub NVDA overview” in the research assistant."))
        return
    result = saved[1]
    for msg in result.get("notices",[]):
        if msg.startswith("僅檢索"):
            st.caption(msg)
    if key=="research_overview":
        rows = result["rows"]
        _grid(rows,tr,"Local availability by source",("label","status","day","provider","preview","basis","key"))
        st.caption(tr("「已收錄」代表有紀錄，請核對日期。空白可能源於未收錄、缺乏代號標籤或時間限制。",
                      "A record can be stale. Missing symbols or a cutoff can hide observations."))
    else:
        _detail(result,tr)


def _guidance(tr,root):
    st.caption(tr("先選一份本機逐字稿，摘錄管理層的單季指引，再核對 SEC 單季實績。只供事後研究。",
                  "Record quarterly guidance from a saved call and compare it with reported SEC figures."))
    sym = _symbol("mh_guidance_symbol",tr)
    if sym.endswith(".HK"):
        st.info(tr("目前只核對美股單季 GAAP 金額。","US quarterly GAAP figures only."))
        return
    calls = client.query("transcript", symbol=sym)["rows"]
    if not calls:
        st.info(tr("本機尚無該股逐字稿。可從「補查缺項」指定交易所及公司財季。",
                   "No transcript saved for this ticker. Select its exchange and quarter under Fill gaps."))
    else:
        i = st.selectbox(tr("逐字稿", "Transcript"), range(len(calls)),key="mh_call_pick",
                         format_func=lambda j: calls[j]["options"]+" · "+calls[j]["day"])
        evidence = calls[i]["evidence_id"]
        with st.expander(tr("核對原文","Check original text")):
            _snapshot(supplement.load(root,evidence),tr)
        metric = st.selectbox(tr("單季 GAAP 指標","Quarterly GAAP metric"),list(guidance_review.METRICS),
                              format_func=guidance_review.METRICS.get,key="mh_guidance_metric")
        unit = guidance_review.UNITS[metric]
        with st.form("mh_guidance_"+evidence[:16]+metric,clear_on_submit=False,enter_to_submit=False):
            quote = st.text_area(tr("逐字稿原文（須包含數值）","Exact quote including a number"),max_chars=1500)
            target = st.text_input(tr("目標財季最後一天","Target fiscal quarter end"),placeholder="YYYY-MM-DD")
            with st.container(horizontal=True):
                low = st.text_input(tr("下限","Low")+" · "+unit)
                high = st.text_input(tr("上限","High")+" · "+unit)
            checked = st.checkbox(tr("我已核對原文、會計口徑、目標季度及單位。金額已換算成美元原值。",
                                     "I checked the quote, GAAP basis, quarter and units (unscaled USD)."))
            if st.form_submit_button(tr("記錄並比對", "Record and compare")):
                if not checked:
                    st.warning(tr("請先核對並勾選確認。", "Please verify the source."))
                else:
                    guidance_review.record(root,sym,quote=quote,evidence_id=evidence,target_day=target.strip(),
                                           metric=metric,low=low,high=high,unit=unit)
                    st.success(tr("已保存，重複指引不會再次新增。","Saved. Exact duplicates are ignored."))
    rows = client.query("guidance_review",symbol=sym,limit=40)["rows"]
    if rows:
        _grid(rows,tr,"Guidance and reported outcomes",("day","metric","low","high","unit","actual","status",
                                                        "quote","accession","recorded_at"))


def _nearby(key,symbol,tr):
    rows = []
    for dataset in RELATED[key]:
        found = client.query(dataset,symbol=symbol,limit=5)["rows"]
        for r in found:
            rows.append(dict(label=unified.KEYS[dataset],day=r["day"],provider=r["provider"],
                             preview=unified.describe(r),basis=r.get("basis","")))
    if rows:
        st.markdown(tr("**已收錄的相關證據**","**Related evidence already saved**"))
        _grid(rows,tr,"Related local observations",("label","day","provider","preview","basis"))
        st.caption(tr("如果這些資料已足夠，可直接返回本機研究。場外沽空成交量、未平倉淡倉及暗池成交各有不同口徑。",
                      "Use these first if sufficient. Off-exchange short volume, short interest and ATS activity differ."))
    else:
        st.caption(tr("本機未見這隻股票的相關紀錄。","No related observations found for this ticker."))


def _supplement(tr,root):
    b = supplement.budget(root)
    st.markdown(tr("**Firecrawl Alexandria · 只限免費方案**","**Firecrawl Alexandria · Free plan only**"))
    st.caption(tr("預設不連線。查詢只傳送選定的公開代號與條件，不會傳送持倉、對話或研究報告。",
                  "Offline by default. Only the public ticker and selected inputs are sent, never positions, chats or reports."))
    st.progress(min(b["reserved"],1000)/1000,
                text=tr(f'本機近 31 天已預留 {b["reserved"]} / 1,000 點，實際餘額以帳戶為準。',
                        f'Local 31-day reservations {b["reserved"]} / 1,000. Team balance checked separately.'))
    if b["unresolved"]:
        st.warning(tr(f'{b["unresolved"]} 次查詢未能確認結果，已保留額度。請先查閱官方用量。',
                      "Some attempts are unresolved. Check team usage before retrying."))
    symbol = _symbol("mh_fc_ticker",tr)
    keys = [k for k in finance_tools.TOOLS if unified.supports(k,symbol)]
    key = st.selectbox(tr("補查項目","Requested data"),keys,key="mh_fc_tool",
                       format_func=lambda k: finance_tools.TOOLS[k]["label"])
    meta = finance_tools.TOOLS[key]
    st.caption(meta["note"])
    fields = {}
    for name,label in finance_tools.UI_FIELDS[key].items():
        if name=="exchange":
            fields[name] = st.selectbox(label,["NASDAQ","NYSE"],index=None,key="mh_fc_exchange_"+key)
        else:
            fields[name] = st.text_input(label,key="mh_fc_input_"+name, max_chars=48)
    _nearby(key,symbol,tr)
    if not all(fields.values()):
        st.info(tr("填妥條件後會先檢查本機有沒有相同資料。","Complete the inputs to check local snapshots."))
        return
    req = supplement.plan(root,key,symbol,fields)
    if req["cached"]:
        st.success(tr("已使用本機相同查詢的快照。本次 0 點。","Reusing a matching snapshot. No credits used."))
        _snapshot(req["cached"],tr)
        return
    if req["local"]:
        st.success(tr("已有相符本機資料，節省此次點數。", "Matching local evidence found. No credits used."))
        if key=="hk_fulltext":
            st.caption(tr("只顯示已存摘錄中的命中。需要其他內容時，請換更具體的關鍵字。",
                          "Matches are limited to saved excerpts. Refine the topic to find other material."))
        _grid(req["local"],tr,"Matching local evidence")
        return
    st.divider()
    st.markdown(tr("**本機缺少相同條件的有效快照**","**No matching current snapshot**"))
    st.code(json.dumps(req["options"],ensure_ascii=False),language="json")
    st.caption(f'{meta["provider"]} · {meta["capability"]} · {meta["cost"]} credits')
    st.caption(tr("請用未綁卡、未啟用增購的 Free 團隊。免費額度與其他外掛共用。接口只回傳方案點數，請自行核實方案名稱。金鑰只供這次提交。",
                  "Use a Free team without billing or top-ups. The API returns plan credits, not a guaranteed plan name. The key is for this submission only."))
    with st.container(horizontal=True):
        st.link_button(tr("Firecrawl 帳戶","Firecrawl account"),"https://www.firecrawl.dev/app/api-keys")
        st.link_button(tr("供應商資料","Provider details"),"https://alexandria.firecrawl.dev/providers/"+meta["provider"])
    with st.form("mh_fc_secret_"+req["fingerprint"][:20],clear_on_submit=True,enter_to_submit=False):
        secret = st.text_input(tr("Firecrawl 金鑰（不寫入設定）","Firecrawl API key (not saved)"),type="password",max_chars=228)
        free = st.checkbox(tr("已確認為 Free 團隊，沒有付款方式、自動增購或超額收費。",
                              "I verified a Free team with no payment method, top-ups or paid overages."))
        save = st.checkbox(tr("我已核對供應商條款，允許在本機保存這筆研究資料。",
                              "I verified that the provider permits local storage for this research."))
        with st.container(horizontal=True):
            check = st.form_submit_button(tr("僅核對額度與接口 · 0 點","Check credits and contract only · 0"))
            read = st.form_submit_button(tr(f'補查一次 · {req["cost"]} 點', f'Fetch once · {req["cost"]} credits'),
                                         disabled=b["remaining"]<req["cost"])
    if check:
        credits = supplement._credits(secret.strip(),free)
        supplement._inspect(secret.strip(),key,req["options"])
        st.success(tr(f"價格及欄位核對成功。團隊餘額 {credits} 點。未調用資料工具。",
                      f"Price and options verified. {credits} team credits left. No data call."))
    elif read:
        with st.spinner(tr("再次核對本機資料、免費額度及價格…","Checking local data, balance and price…")):
            obj = supplement.acquire(root,key,symbol,fields,secret=secret,confirmed=free,allow_storage=save)
        st.session_state.pop("mh_unified_result",None)
        st.success(tr("已存入本機研究資料。","Saved to the local research store."))
        _snapshot(obj,tr)


def render(page,tr):
    from runtime import storage_root
    try:
        if page=="directory":
            _directory(tr)
        elif page=="gaps":
            _supplement(tr,storage_root())
        elif page=="guidance":
            _guidance(tr,storage_root())
        else:
            _explore(tr)
    except ValueError as e:
        st.warning(str(e)[:220])
    except unified.SAFE_ERRORS:
        st.error(tr("資料暫不可讀。請檢查本機來源及最近一次使用紀錄。","Unable to verify the source. Check the latest receipt."))
