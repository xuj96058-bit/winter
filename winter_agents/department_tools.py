"""Dispatch supported research questions to existing Winter calculators, using their native receipts."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata


TASKS = (
    ("market_hub", "research", r"(?:金融)?數據中心|(?:金融)?数据中心|\bmarket\s+hub\b"),
    ("journal", "execution", r"交易日[誌志]|影子(?:策略|規則|规则)|trade journal|shadow (?:strategy|rule)"),
    ("paper_performance", "execution", r"模[擬拟](?:交易|盤|盘|帳戶|账户|帳本|账本).{0,12}(?:表現|表现|績效|绩效|持倉|持仓|成交紀錄|成交记录|對帳結果|对账结果)|(?:paper (?:trading|account|ledger)).{0,20}(?:performance|holdings|fills|reconciliation)"),
    ("lookthrough", "risk", r"穿透持股|穿透(?:風險|曝險|敞口)|ETF\s*穿透|間接持股|间接持股|look[- ]through exposure"),
    ("portfolio_risk", "risk", r"(?<![a-z0-9_])VaR(?![a-z0-9_])|尾部風險|尾部风险|預期短缺|expected shortfall"),
    ("bond", "risk", r"債券估值|债券估值|債價|债价|債券.{0,14}(?:存續期|凸性|價格)|bond (?:price|valuation|duration)"),
    ("options", "strategy", r"期權情境|期权情境|比較期權組合|比較.{0,12}(?:認購|認沽|看漲|看跌).{0,24}(?:價差|價差組合)|option (?:scenario|strategies)"),
    ("option_chain", "strategy", r"期權鏈|期权链|options? chain"),
    ("performance", "execution", r"出入金績效|出入金绩效|現金流績效|cash.flow performance|(?<![a-z0-9_])XIRR(?![a-z0-9_])"),
    ("sector_comparison", "strategy", r"(?:52\s*(?:週|周|week).{0,28}20\s*(?:日|天|day)|20\s*(?:日|天|day).{0,28}52\s*(?:週|周|week))"),
    ("fred", "research", r"(?<![a-z0-9_])FRED(?![a-z0-9_])"),
    ("13f", "research", r"(?<![a-z0-9_])13F(?![a-z0-9_])"),
    ("stockflow", "research", r"(?:中港)?個股資金流|个股资金流"),
    ("north", "research", r"北向資金|北向资金|northbound flows?"),
    ("south", "research", r"南向資金|南向资金|southbound flows?"),
    ("hkex", "research", r"滬深港通|沪深港通|stock connect"),
)
PUBLIC = {"fred", "13f", "hkex", "stockflow", "north", "south", "option_chain"}
DATE = r"\d{4}-\d\d-\d\d"


def dispatch(question, *, options):
    if not options.get("autonomous_research") or options.get("report_id") or options.get("continue_result_id"):
        return None
    text = unicodedata.normalize("NFKC", question)
    if re.search(r"下單|下单|發出委託|送出委託|place (?:an? )?order|如何|什麼是|什么是|what is|how (?:do|to)", text, re.I):
        return None
    from . import department_research_tools
    research_tool = department_research_tools.dispatch(question, options=options)
    if research_tool and research_tool["action"] in ("link_hypothesis","audit_observation"):
        return research_tool
    scenario = re.search(r"ETF",text,re.I) and all(field in text for field in ('"weights_pct"','"daily_multiples"','"returns_pct"'))
    if options.get("research_mode")=="investment_research" and (
            scenario or re.search(r"VaR|預期短缺|expected shortfall|尾部風險",text,re.I)):
        from early_winter.analyst_roster import ANALYST_PROFILES
        named = any(re.search(r"(?<![a-z])"+re.escape(key)+r"(?![a-z])", text, re.I) for key in ANALYST_PROFILES)
        if named or re.search(r"投資分析部|市場研究部|分析師|(?<![a-z])A1(?![a-z])|analyst",text,re.I):
            return None
    if scenario:
        return dict(action="etf_scenario",department="research")
    for name, department, pattern in TASKS:
        if re.search(pattern, text, re.I):
            return dict(action=name, department=department)
    return research_tool


def _json_inputs(text):
    start = text.find("{")
    if start < 0:
        return {}
    value, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(value, dict):
        raise ValueError("請提供這次研究的計算條件。 / Specify the calculation inputs.")
    return value


def _dates(text):
    return [date.fromisoformat(s).isoformat() for s in re.findall(DATE, text)]


def _journal(job, fields, t):
    from pathlib import Path
    from early_winter import task_documents
    from . import vibe_strategy_hub
    journal = {}
    prices = {}
    for ref in job.get("department_input_references", []):
        if ref.get("origin") != "task_document" or Path(ref["title"]).suffix.lower() not in (".csv", ".xlsx", ".xls"):
            continue
        group = prices if "journal closing prices" in ref.get("excerpt", "") else journal
        group[ref["doc_id"]] = ref
    if len(journal) > 1:
        journal = {key: ref for key, ref in journal.items() if ref["title"] in job["question"]}
    if len(prices) > 1:
        prices = {key: ref for key, ref in prices.items() if ref["title"] in job["question"]}
    if len(journal) != 1:
        raise ValueError(t("請在本題附上一份原始成交 CSV 或 Excel；若有多份，請在問題中寫出要分析的檔名。",
                           "Attach an execution CSV or Excel file. Name the desired journal if several match."))
    refs = list(journal.values()) + list(prices.values())
    blobs = [task_documents.read_original(job["attachment_store"], job["conversation_id"], ref["doc_id"]) for ref in refs]
    result = vibe_strategy_hub.journal(blobs[0], Path(refs[0]["title"]).suffix.lower(), blobs[1] if len(blobs)>1 else None,
                                       as_of=job["as_of"][:10])
    signature = hashlib.sha256(json.dumps(result,sort_keys=True,allow_nan=False).encode()).hexdigest()
    notes = [{k:v for k,v in ref.items() if k not in ("excerpt","title")} for ref in refs]
    for note in notes:
        note.update(department="execution", usage="cited")
    message = t("執行部已完成成交配對及影子規則檢查。", "Execution completed FIFO pairing and the shadow-rule analysis.")
    return dict(fields, id="DT-"+signature, revision_id=signature, status="completed", markdown=message,
                summary=message, detail=result, evidence=[], evidence_ids=[ref["id"] for ref in notes],
                required_task_sources=[ref["id"] for ref in notes], department_references=notes)


def _public_inputs(action, text, day):
    days = _dates(text)
    if action == "fred":
        series = re.search(r"fred\s*(?:的?序列(?:代碼)?|series)?[\s:：,，]*([a-z][a-z0-9_]{1,39})(?![a-z0-9_])", text, re.I)
        if not series:
            raise ValueError("請給 FRED 序列代碼，例如 DGS10。 / Supply a FRED series ID.")
        start = days[0] if days else (date.fromisoformat(day) - timedelta(days=90)).isoformat()
        return dict(series=series[1].upper(), start=start, end=days[-1] if len(days)>1 else day)
    if action == "13f":
        quarter = re.search(r"\d{4}Q[1-4]", text, re.I)
        manager = re.search(r"(?<!\d)\d{10}(?!\d)", text)
        if not quarter or not manager:
            raise ValueError("請給機構的十位 CIK 與季度，例如 0001759760、2026Q3。 / Supply a manager CIK and quarter.")
        return dict(manager=manager[0], quarter=quarter[0].upper())
    if action == "hkex":
        return dict(date=days[-1] if days else day)
    if action == "option_chain":
        symbols = [s for s in re.findall(r"(?<![A-Za-z])[A-Z][A-Z0-9.\-]{0,14}(?![A-Za-z])", text)
                   if s not in {"US", "ETF", "USD"}]
        if not symbols:
            ticker = re.search(r"(?:期[權权][鏈链]|options? chain)\s*(?:for\s+)?[:：]?\s*([a-z][a-z0-9.\-]{0,14})(?![a-z0-9.\-])", text, re.I)
            if ticker:
                symbols = [ticker[1].upper()]
        if len(symbols) != 1:
            raise ValueError("請提供一個標的代碼，例如 AAPL。 / Supply one ticker, e.g. AAPL.")
        expiry = int(datetime.fromisoformat(days[-1]).replace(tzinfo=timezone.utc).timestamp()) if days else None
        return dict(ticker=symbols[0], expiration=expiry)
    match = re.search(r"(\d+)\s*(?:日|天|days?)", text, re.I)
    inputs = dict(days=int(match[1]) if match else 5)
    if action == "stockflow":
        code = re.search(r"\d{5,6}\.(?:SH|HK|SZ)(?![a-z0-9])", text, re.I)
        if not code:
            raise ValueError("請給帶市場尾碼的股票代號，例如 00700.HK。 / Supply the exchange-qualified ticker.")
        inputs["code"] = code[0].upper()
    return inputs


def _scenario_inputs(text):
    """Read a single option and vertical spread sharing the named long leg."""
    side = "call" if re.search(r"認購|看漲|call", text, re.I) else "put" if re.search(r"認沽|看跌|put", text, re.I) else None
    buy = re.search(r"(?:買入|买入|buy)\s*(?:(?:行使價|履約價|strike)\s*)?(\d+(?:\.\d+)?)\s*(?:(?:認購|認沽|call|put)\s*)?[,，、 ]*(?:權利金|期權金|premium)\s*(\d+(?:\.\d+)?)", text, re.I)
    sell = re.search(r"(?:賣出|卖出|sell)\s*(?:(?:行使價|履約價|strike)\s*)?(\d+(?:\.\d+)?)\s*(?:(?:認購|認沽|call|put)\s*)?[,，、 ]*(?:權利金|期權金|premium)\s*(\d+(?:\.\d+)?)", text, re.I)
    spot = re.search(r"(?:現價|现价|spot)\s*(\d+(?:\.\d+)?)", text, re.I)
    days = re.search(r"(\d+)\s*(?:日|天|days?)\s*(?:後?到期|后到期|to expir)", text, re.I)
    vol = re.search(r"(?:波動率|波动率|volatility)\s*(\d+(?:\.\d+)?)\s*%", text, re.I)
    complex_terms = (len(re.findall(r"(?:買入|买入|buy|賣出|卖出|sell)", text, re.I)) != 2 or
                     bool(re.search(r"\d+\s*(?:張|口|contracts)|無風險|利率|手續費|佣金|乘數|risk.free|commission|multiplier", text, re.I))
                     or bool(re.search(r"認購|看漲|call", text, re.I) and re.search(r"認沽|看跌|put", text, re.I)))
    if complex_terms or not (side and buy and sell and spot and days and vol and re.search(r"價差|价差|spread", text, re.I)):
        raise ValueError("請列出各組期權腿與條件。例如：比較單一認購和價差，現價100，60天到期，波動率25%，買入100權利金4，賣出110權利金1。多腿設定也可貼上 JSON。")
    leg = dict(option_type=side, strike=float(buy[1]), qty=1, premium=float(buy[2]))
    short = dict(option_type=side, strike=float(sell[1]), qty=-1, premium=float(sell[2]))
    return dict(strategies=[dict(name="Long "+side, legs=[leg]), dict(name=side.title()+" spread", legs=[leg,short])],
                entry_spot=float(spot[1]), expiry_days=int(days[1]), volatility=float(vol[1])/100,
                risk_free_rate=.04, multiplier=100., commission_rate=0.)


def _cashflow_inputs(text):
    valuations, flows = [], []
    for match in re.finditer(r"("+DATE+r")\s*(估值|資產淨值|净值|nav|入金|出金|供款|提款|deposit|withdrawal)\s*[:：]?\s*(\d+(?:,\d{3}(?!\d))*(?:\.\d+)?)", text, re.I):
        day, label, raw = match.groups()
        amount = float(raw.replace(",", ""))
        if label.lower() in ("估值", "資產淨值", "净值", "nav"):
            valuations.append(dict(date=day, value=amount))
        else:
            incoming = label.lower() in ("入金", "供款", "deposit")
            flows.append(dict(date=day, amount=-amount if incoming else amount,
                              kind="contribution" if incoming else "withdrawal"))
    if len(valuations) < 2 or len(valuations) + len(flows) != len(_dates(text)):
        raise ValueError("請列出日期及估值、入金或出金，例如「2025-01-01估值100，2025-07-01入金50，2025-07-01估值160，2025-12-31估值176」。")
    currencies = re.findall(r"(?<![A-Z])(?:USD|HKD|CNY|EUR|GBP|JPY)(?![A-Z])", text, re.I)
    if len({c.upper() for c in currencies}) > 1:
        raise ValueError("請將估值和出入金換算為同一貨幣後再計算。")
    return dict(currency=currencies[0].upper() if currencies else "USD", valuations=valuations, flows=flows)


def _calculate(action, text, job, language):
    from . import vibe_finance as finance
    from .output_language import wording
    t = wording(language)
    day = date.fromisoformat(job["as_of"][:10]).isoformat()
    inputs = _json_inputs(text)
    digest = None
    if action == "market_hub":
        from .market_hub.questions import calculate
        return calculate(text, inputs, job, t)
    if action == "etf_scenario":
        from early_winter.analyst_finance import run as calculate_finance
        from .analyst_finance_report import section
        ledger = {}
        result = calculate_finance({"kind":"etf","spec_json":json.dumps(inputs)}, {},day+"T00:00:00+00:00","A1",ledger)
        if not ledger:
            raise ValueError(t("請核對權重、倍數和每日回報。","Check weights, multiples and daily returns."))
        return (section(list(ledger.values()),t,local=True), result["result"], inputs,
                t("本題的 ETF 假設條件","Supplied ETF scenario assumptions"),None)
    if action == "paper_performance":
        from pathlib import Path
        from . import research_archives
        root = Path(__file__).resolve().parents[1]
        scope = dict(cutoff=job["as_of"], conversation_id=job.get("conversation_id"))
        accounts, orders = [], []
        for header in research_archives.list_archives(root, **scope):
            if not header["id"].startswith(("ledger-", "futu-")):
                continue
            item = research_archives.read_archive(root, header["id"], **scope)
            if not item:
                continue
            record = item["detail"]
            if header["id"].startswith("ledger-"):
                account = record.get("account")
                if not account:
                    continue
                perf = 100 * (account["nav"]/account["capital"]-1) if account.get("capital") else None
                accounts.append(dict(archive_id=header["id"], archive_revision=header["revision"],
                                     return_pct=perf, **record))
            else:
                orders.append(dict(archive_id=header["id"], archive_revision=header["revision"], **record))
        if not accounts and not orders:
            raise ValueError(t("截至本題日期沒有可核對的已授權帳本或 Futu 模擬紀錄。",
                               "No authorized ledger or Futu paper record is available by this cutoff."))
        summary = t("已授權本機帳本", "Authorized local ledgers") + f" {len(accounts)} · " + t("Futu 模擬紀錄", "Futu paper records") + f" {len(orders)}"
        for row in accounts[:3]:
            summary += f"\n\n{row['id']} · {row['mode']} · NAV USD {row['account']['nav']:,.2f}"
            if row["return_pct"] is not None:
                summary += f" · {row['return_pct']:+.2f}%"
        return summary, dict(accounts=accounts, futu=orders), dict(cutoff=day), t("已授權模擬帳本及委託回報", "Authorized paper ledgers and execution receipts"), None
    if action in PUBLIC:
        historical = job.get("options", {}).get("research_mode") == "archive" or day < datetime.now(timezone.utc).date().isoformat()
        params = inputs or _public_inputs(action, text, day)
        if action == "option_chain":
            if historical:
                raise ValueError(t("這個期權鏈查詢需要截至當日保存的報價。", "A historical option chain requires quotes saved by the cutoff."))
            data = finance.calculate("chain", params)
            summary = t("期權鏈報價已取得", "Option chain retrieved") + " · " + params["ticker"]
            source = str(data.get("source") or params["ticker"])
        else:
            from . import vibe_research_hub as hub
            if historical:
                packet = next((row for row in hub.records("public_data")
                               if row["kind_name"] == action and row["query"] == params
                               and row["retrieved_at"][:10] <= day), None)
                if not packet:
                    raise ValueError(t("截至該日沒有符合查詢條件的封存版本。", "No matching vintage was captured by the cutoff."))
            else:
                packet = hub.capture(action, **params)
            data = packet["result"]["data"]
            source, digest = packet["source"], packet["id"]
            summary = t("公開資料已取得", "Public series retrieved") + " · " + str(params)
            for key in ("observations", "positions", "history"):
                if isinstance(data.get(key), list) and data[key]:
                    summary += " · " + t("紀錄數", "Records") + " " + str(len(data[key]))
                    if key == "observations":
                        summary += " · " + str(data[key][-1])
                    break
        return summary, data, params, source, digest
    if action == "lookthrough":
        from . import vibe_exposure, vibe_lookthrough
        positions = inputs.get("positions")
        if not positions:
            funds = {"QQQ", "SPY", "VOO", "IVV", "QQQM", *vibe_lookthrough.SECTORS,
                     *(item["fund"] for item in vibe_exposure.history("ETF"))}
            entries = re.findall(r"(?:(股票|基金|ETF|現金|equity|fund|cash)\s+)?(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9.\-]{0,14})\s*[:：]?\s*(\d+(?:\.\d+)?)\s*%", text, re.I)
            rows = []
            for label, symbol, weight in entries:
                symbol = symbol.upper()
                kind = {"股票":"equity","基金":"fund","etf":"fund","現金":"cash"}.get(label.lower(), label.lower())
                if not kind and symbol not in funds | {"USD", "CASH"}:
                    raise ValueError("請標明持倉類型，例如「基金 QQQ 80%、股票 AAPL 20%」。")
                rows.append(",".join((kind or ("fund" if symbol in funds else "cash"), symbol, weight)))
            positions = "\n".join(["kind,symbol,weight_pct", *rows])
        data = vibe_exposure.analyze(positions, day, inputs.get("name_limit_pct", 20))
        summary = t("可辨識股票曝險", "Disclosed equity exposure") + f" {data['known_equity_pct']:.2f}% · " + t("未能穿透", "Unclassified") + f" {data['unclassified_pct']:.2f}%"
        return summary, data, dict(positions=data["positions"], name_limit_pct=data["name_limit_pct"]), t("本題持倉與已公布持股資料", "Task positions and dated fund disclosures"), None
    if action == "portfolio_risk":
        if inputs.get("closes"):
            params = inputs
            if any(row["date"][:10] > day for row in params["closes"]):
                raise ValueError("行情日期超過研究截止日。 / Price data extends beyond the cutoff.")
            source = t("本次提供的行情及權重", "Prices and weights supplied in this task")
        else:
            pairs = re.findall(r"(?<![A-Za-z])([A-Za-z]{2,6})\s*[:：]?\s*([+-]?\d+(?:\.\d+)?)\s*%", text)
            weights = inputs.get("weights") or {s.upper(): float(value)/100 for s,value in pairs}
            if not weights or len(pairs) != len({s.upper() for s,_ in pairs}):
                raise ValueError("請提供各 ETF 及權重，例如 XLK 60%、XLV 40%。 / Specify ETF weights.")
            match = re.search(r"(\d+)\s*(?:個?交易日|天|日|sessions|days)", text, re.I)
            lookback = inputs.get("observations", int(match[1]) if match else 252)
            params, digest = finance.archive_risk(weights, lookback, as_of=day)
            source = t("Winter 板塊 ETF 歷史行情", "Winter archived sector ETF prices")
        data = finance.calculate("risk", params)
        tail = data["tail_risk"]
        summary = f"95% VaR {tail['var_95']:.2%} · ES {tail['expected_shortfall_95']:.2%} · 99% VaR {tail['var_99']:.2%}"
        window = dict(weights=params["weights"], observations=len(params["closes"])-1,
                      first=params["closes"][0]["date"], last=params["closes"][-1]["date"])
        return summary, data, window, source, digest
    if action == "sector_comparison":
        from . import assistant_research, sector_history_archive, strategy_comparison
        dates = _dates(text)
        if len(dates) not in (0, 2):
            raise ValueError("請指定起訖兩個日期，或比較整段封存行情。 / Specify both dates or use the archived window.")
        start, end = dates or list(strategy_comparison.PERIODS[0][:2])
        if dates and end > day:
            raise ValueError("比較終點超過研究截止日。 / Comparison exceeds the cutoff.")
        end = min(end, day)
        bars, source = sector_history_archive.load_verified()
        prior = next((r for r in strategy_comparison.history()
                      if r["requested_start"] == start and r["requested_end"] == end), None)
        report = strategy_comparison.load(prior["id"]) if prior else None
        if not report or report["source"] != source or re.search(r"重跑|重新回測|rerun", text, re.I):
            report = strategy_comparison.store(strategy_comparison.build(bars, source, start, end, start+" – "+end))
        metrics = {case:{rule:book["metrics"] for rule,book in values["books"].items()}
                   for case,values in report["scenarios"].items()}
        summary = f"{report['start']} – {report['end']} · " + " / ".join(
            f"{rule} {v['return_pct']:+.2f}%" for rule,v in metrics["base"].items())
        books = {case+"/"+rule: book for case,scenario in report["scenarios"].items()
                 for rule,book in scenario["books"].items()}
        review = assistant_research.risk_review(dict(strategies=books, id=report["id"], as_of=day,
                                               initial_cash=report["protocol"]["initial_cash"]), language)
        data = dict(metrics=metrics, risk_review=review, strategy_version=report["id"])
        return summary + " · " + review["summary"], data, dict(start=start, end=end), report["id"], source["sha256"]
    if action == "bond" and not inputs:
        def number(label):
            m = re.search(label + r"[\s:：]*(\d+(?:\.\d+)?)", text, re.I)
            if not m:
                raise ValueError("請給面值、票息率、到期收益率、剩餘年數和付息頻率。例如：面值100，票息5%，到期收益率4%，5年，半年付息。")
            return float(m[1])
        years = re.search(r"(\d+)\s*(?:年|years?)", text, re.I)
        frequencies = [(r"半年|semiannual",2), (r"每季|季度|quarterly",4), (r"每月|monthly",12), (r"每年付息|年付息|annual",1)]
        freq = next((n for pattern,n in frequencies if re.search(pattern, text, re.I)), None)
        if not years or not freq:
            raise ValueError("請提供剩餘年數與付息頻率。 / Supply the remaining term and coupon frequency.")
        inputs = dict(face=number(r"(?:面值|face)"), coupon_rate=number(r"(?:票息率?|coupon)")/100,
                      ytm=number(r"(?:到期收益率|殖利率|yield)")/100, periods=int(years[1])*freq, frequency=freq)
    if not inputs and action == "options":
        inputs = _scenario_inputs(text)
    if action == "performance" and not inputs:
        inputs = _cashflow_inputs(text)
    if action == "performance" and any(row["date"][:10] > day for row in [*inputs["valuations"], *inputs["flows"]]):
        raise ValueError("帳戶資料超過研究截止日。 / Account data extends beyond the cutoff.")
    data = finance.calculate(action, inputs)
    if action == "bond":
        summary = t("理論債價", "Model price") + f" {data['price']:.4f} · DV01 {data['dv01']:.4f}"
    elif action == "options":
        summary = " / ".join(f"{s['name']} · {t('開倉淨成本','entry cost')} {s['summary']['entry_cost']}" for s in data["strategies"])
    else:
        values = data["summary"]
        summary = f"TWR {values['time_weighted_return']:.2%}" if values.get("time_weighted_return") is not None else t("已計算出入金績效", "Cash-flow performance calculated")
    return summary, data, inputs, t("本次提供的計算條件", "Inputs supplied in this task"), None


def run(tool_request, job, progress):
    from . import department_research_tools
    if tool_request["action"] in department_research_tools.ACTIONS:
        return department_research_tools.run(tool_request, job, progress)
    action, department = tool_request["action"], tool_request["department"]
    language = job.get("options", {}).get("output_language", "zh-Hant")
    from .output_language import wording
    t = wording(language)
    progress("department_calculation", t("正在核對資料及計算條件。", "Checking source data and calculation inputs."))
    fields = dict(type="department_analysis", department=department, tool=action, as_of=job["as_of"], output_language=language)
    try:
        if action == "journal":
            return _journal(job, fields, t)
        summary, values, params, source, digest = _calculate(action, unicodedata.normalize("NFKC", job["question"]), job, language)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
        summary = t("這次研究尚缺可用資料或條件。", "This calculation needs valid data or inputs.") + " " + str(exc)[:450]
        return dict(fields, status="incomplete", summary=summary, markdown=summary, evidence=[])
    receipt = hashlib.sha256(json.dumps([params, values], sort_keys=True, ensure_ascii=False,
                                        allow_nan=False).encode()).hexdigest()
    evidence = dict(id=digest or receipt, title=source, version=digest or receipt,
                    locator=source, origin="department_calculation", department=department, usage="cited")
    if source.startswith("https://"):
        evidence["url"] = source
    sources = [evidence]
    if action == "paper_performance":
        sources += [dict(id=row["archive_id"], title=row.get("id") or row.get("version_id") or row["archive_id"],
                         version=row["archive_revision"], locator=row["archive_id"], origin="department_calculation",
                         department=department, usage="cited") for row in values["accounts"] + values["futu"]]
    if action == "lookthrough":
        for fund in values["funds"]:
            if fund.get("snapshot_id"):
                source = dict(id=fund["snapshot_id"], title=fund["fund"], version=fund["snapshot_id"],
                              date=fund["holdings_date"], locator=fund["source"] or fund["snapshot_id"],
                              origin="department_calculation", department=department, usage="cited")
                if source["locator"].startswith("https://"):
                    source["url"] = source["locator"]
                sources.append(source)
    return dict(fields, id="DT-"+receipt, status="completed", revision_id=receipt,
                summary=summary, markdown=summary, inputs=params, detail=values,
                department_references=sources, evidence=sources)
