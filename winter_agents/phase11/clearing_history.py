"""Cited US merger events for the four historical development cohorts.

Offline, deliberately finite coverage. The legal transaction date, the date
on which completion was observable and the first permissible opening auction
are separate. Links are evidence for corporate terms, never proof of delivery
to an individual broker. Sessions and security identities come from the caller.
"""
from __future__ import annotations

from .clearing_actions import known_at_open
from .clearing_lots import name, stamp


def _event(symbol, kind, legal, known, opening, reason, references, *, published_et=None,
           last_trade=None, successor=None, ratio=None, cash=None, **facts):
    same_open = known == opening and published_et is not None and published_et < "09:30:00"
    row = dict(id=f"{symbol}-{kind}-{legal}", symbol=symbol, kind=kind,
               legal_effective=legal, known_on=known, effective=opening,
               before_open=same_open, published_et=published_et,
               confirmed=True, source=references[0], references=references,
               reason=reason, locked=kind in ("halt", "delist"), **facts)
    if last_trade:
        row["last_trade"] = last_trade
    if cash is not None:
        row.update(cash=cash, available_on=None)
    if successor:
        row.update(successor=successor, successor_basis="raw", ratio=ratio, tradable_on=None,
                   fraction="keep", fraction_assumption="研究保留零碎股，現實可能折現，未核實個別券商實際處理。")
    return row


def _recent():
    return [
        _event("PBCT", "exchange", "2022-04-02", "2022-04-02", "2022-04-04",
               "M&T 週六公布完成交易。按普通股換股，排除優先股 PBCTP。",
               ["https://ir.mtb.com/news-releases/news-release-details/mt-bank-corporation-completes-acquisition-peoples-united",
                "https://www.sec.gov/Archives/edgar/data/36270/000119312521129024/d112098d424b3.htm",
                "https://nasdaqtrader.com/TraderNews.aspx?id=ECA2022-56"],
               last_trade="2022-04-01", successor="MTB", ratio=.118),
        _event("DISCK", "exchange", "2022-04-08", "2022-04-08", "2022-04-11",
               "Discovery 及 AT&T 公布完成合併。原 Series C 每股換一股 WBD，週一首次正常交易。",
               ["https://ir.wbd.com/news-and-events/financial-news/financial-news-details/2022/Combination-of-Discovery-and-WarnerMedia-Creates-Warner-Bros.-Discovery-Global-Leader-in-Entertainment-and-Streaming/",
                "https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2022-63"],
               last_trade="2022-04-08", successor="WBD", ratio=1.),
        _event("CERN", "cash", "2022-06-08", "2022-06-08", "2022-06-08",
               "Oracle 完成 Cerner 收購。依 Nasdaq 的每股現金條款與開盤前 SEC 收件時間。",
               ["https://www.nasdaqtrader.com/TraderNews.aspx?id=eca2022-127",
                "https://www.sec.gov/Archives/edgar/data/1341439/000119312522169835/0001193125-22-169835-index.htm",
                "https://www.sec.gov/Archives/edgar/data/1341439/000119312522169835/d290344d8k.htm"],
               published_et="08:49:36", last_trade="2022-06-07", cash=95.),
        _event("CTXS", "halt", "2022-09-29", "2022-09-29", "2022-09-30",
               "Nasdaq 確認前一晚 20:00 美東時間停牌。今早僅停單，未確認現金權益。",
               ["https://www.nasdaqtrader.com/TraderNews.aspx?id=eca2022-262"], last_trade="2022-09-29"),
        _event("CTXS", "cash", "2022-09-30", "2022-09-30", "2022-10-03",
               "Nasdaq 刊載完成公告時間正值 09:30。延至週一開盤確認每股 104 美元，不回補停牌日估值。",
               ["https://www.nasdaq.com/press-release/vista-equity-partners-and-evergreen-coast-capital-announce-the-completion-of-the",
                "https://www.nasdaqtrader.com/TraderNews.aspx?id=eca2022-262",
                "https://www.vistaequitypartners.com/news/vista-equity-partners-and-evergreen-coast-capital-announce-the-completion-of-the-transaction-to-acquire-citrix-systems-and-combine-it-with-tibco-software/"],
               published_et="09:30:00", last_trade="2022-09-29", cash=104.),
        _event("DRE", "exchange", "2022-10-03", "2022-10-03", "2022-10-03",
               "Prologis 於美東時間 09:00 公布完成。每股換 0.475 股，正式條款的零碎股採現金代替。",
               ["https://ir.prologis.com/news-events/press-releases/detail/941/prologis-closes-acquisition-of-duke-realty",
                "https://www.prnewswire.com/news-releases/prologis-closes-acquisition-of-duke-realty-301638890.html",
                "https://ir.prologis.com/financials/sec-filings/content/0001104659-22-104144/tm2224957d7_ex99-1.htm",
                "https://www.sec.gov/Archives/edgar/data/783280/000087666122000803/ruleprovisionnotice.htm",
                "https://ir.prologis.com/financials/sec-filings/content/0001104659-22-105238/tm2227221d1_8k.htm"],
               published_et="09:00:00", successor="PLD", ratio=.475),
        _event("ATVI", "cash", "2023-10-13", "2023-10-13", "2023-10-13",
               "Microsoft 收購已在開盤前完成。Nasdaq 公布每股 95 美元，SEC 於開盤前收件。",
               ["https://nasdaqtrader.com/TraderNews.aspx?id=ECA2023-588",
                "https://www.sec.gov/Archives/edgar/data/718877/0001104659-23-108985-index.htm"],
               published_et="08:34:52", last_trade="2023-10-12", cash=95.),
        _event("SPLK", "cash", "2024-03-18", "2024-03-18", "2024-03-18",
               "Cisco 收購 Splunk 已在開盤前完成。每股現金 157 美元。",
               ["https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2024-132",
                "https://www.sec.gov/Archives/edgar/data/1353283/000110465924035289/0001104659-24-035289-index.htm"],
               published_et="08:40:31", last_trade="2024-03-15", cash=157.),
        _event("DFS", "exchange", "2025-05-18", "2025-05-18", "2025-05-19",
               "Capital One 週日公布收購 Discover 已完成。普通股按既定比例轉換，正式條款零碎股折現。",
               ["https://www.capitalone.com/about/newsroom/capital-one-completes-acquisition-of-discover/",
                "https://www.sec.gov/Archives/edgar/data/927628/000092762825000092/cof-20241231.htm",
                "https://www.sec.gov/Archives/edgar/data/1393612/000119312525122107/d928199d8k.htm"],
               successor="COF", ratio=1.0192),
        _event("WBA", "delist", "2025-08-28", "2025-08-28", "2025-08-28",
               "每股除 11.45 美元外，另有不可轉讓的 DAP 或有收益權。未核實完整價值，凍結且不入帳。",
               ["https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2025-463",
                "https://www.sec.gov/Archives/edgar/data/1618921/000119312525190603/0001193125-25-190603-index.htm",
                "https://www.sec.gov/Archives/edgar/data/1618921/000119312525190603/d87240d8k.htm"],
               published_et="09:14:30", last_trade="2025-08-27"),
        _event("FISV", "rename", "2025-11-11", "2025-10-29", "2025-11-11",
               "Fiserv 由 NYSE 轉至 Nasdaq，FI 改為 FISV。僅識別資料，不補缺價、不改股數、不假設可交易。",
               ["https://investors.fiserv.com/news-releases/news-release-details/fiserv-announces-transfer-stock-exchange-listing-nasdaq",
                "https://investors.fiserv.com/static-files/8398ca9a-e313-4fc2-8590-a98da642999e#page=40"],
               old_symbol="FI", new_symbol="FISV", metadata_only=True),
        _event("K", "cash", "2025-12-11", "2025-12-11", "2025-12-11",
               "NYSE 通知 Kellanova 停牌及每股現金 83.50 美元。SEC 於開盤前收件。",
               ["https://www.sec.gov/Archives/edgar/data/55067/000087666125000958/ruleprovisionnotice.htm",
                "https://www.sec.gov/Archives/edgar/data/55067/000087666125000958/0000876661-25-000958-index.htm"],
               published_et="09:28:22", cash=83.50),
    ]


def _earlier():
    # Preserve archive suffixes to avoid joining a modern issue by ticker.
    return [
        _event("CEG~201203", "exchange", "2012-03-12", "2012-03-12", "2012-03-13",
               "Constellation Energy 公告翌日開盤前停止買賣。每股轉換為 0.93 股 Exelon。",
               ["https://www.sec.gov/Archives/edgar/data/9466/000119312512115152/d315958dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/9466/000119312512115152/d315958d8k.htm"],
               successor="EXC", ratio=.93),
        _event("MHS~201203", "exchange", "2012-04-02", "2012-04-02", "2012-04-03",
               "Medco 與 Express Scripts 合併。每股收 28.80 美元及 0.81 股，以歷史 ESRX 識別碼承接。",
               ["https://www.sec.gov/Archives/edgar/data/1532063/000119312512144950/d327921dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/1170650/000119312512144957/d328745d8k.htm"],
               successor="ESRX~201812", ratio=.81, cash=28.80),
        _event("EP~201205", "delist", "2012-05-25", "2012-05-24", "2012-05-25",
               "Kinder Morgan 公告翌日凌晨生效。現金及股票的分配涉及選擇、比例與認股權證，凍結。",
               ["https://www.sec.gov/Archives/edgar/data/1506307/000119312512253766/d361051dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/1506307/000119312512246139/d357786dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/1506307/000150630712000056/kmi8ka060112ex99_1.htm"]),
        _event("NVLS~201206", "exchange", "2012-06-04", "2012-06-04", "2012-06-05",
               "Lam Research 公布完成收購 Novellus，每股換 1.125 股。",
               ["https://www.sec.gov/Archives/edgar/data/707549/000119312512258810/d358975dex991.htm"], successor="LRCX", ratio=1.125),
        _event("PGN~201207", "exchange", "2012-07-02", "2012-07-02", "2012-07-03",
               "Progress Energy 轉入 Duke Energy。使用已計入合股效果的最終比例。",
               ["https://news.duke-energy.com/releases/duke-energy-progress-energy-complete-merger",
                "https://www.sec.gov/Archives/edgar/data/17797/000119312512293903/d376434d8k.htm"], successor="DUK", ratio=.87083),
        _event("GR~201207", "cash", "2012-07-26", "2012-07-26", "2012-07-27",
               "United Technologies 收購 Goodrich，普通股每股 127.50 美元。",
               ["https://www.sec.gov/Archives/edgar/data/101829/000119312512317134/d385777dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/42542/000119312512328867/d388891d8k.htm"], cash=127.50),
        _event("CVH~201305", "exchange", "2013-05-07", "2013-05-07", "2013-05-08",
               "Aetna 報告完成收購 Coventry。按每股 27.30 美元及 0.3885 股處理，現金與股份分別交付。",
               ["https://www.sec.gov/Archives/edgar/data/1122304/000095010313002893/dp38134_8k.htm"], successor="AET", ratio=.3885, cash=27.30),
        _event("HNZ~201306", "cash", "2013-06-07", "2013-06-07", "2013-06-10",
               "Heinz 收購完成，每股 72.50 美元。公告指 6 月 7 日收市後停止交易。",
               ["https://www.sec.gov/Archives/edgar/data/46640/000119312513258009/d555504dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/46640/000119312513258009/d555504d8k.htm"], last_trade="2013-06-07", cash=72.50),
        _event("VMED", "delist", "2013-06-07", "2013-06-07", "2013-06-10",
               "Virgin Media 權益同時包含 Liberty Global 兩種股份與現金，單一後繼股不足以完整入帳。",
               ["https://www.sec.gov/Archives/edgar/data/1316631/000119312513251856/d548311dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/1270400/000119312513256243/d552872d8k.htm"]),
        _event("BMC~201309", "cash", "2013-09-10", "2013-09-10", "2013-09-11",
               "BMC Software 私有化完成，每股 46.25 美元。",
               ["https://www.sec.gov/Archives/edgar/data/835729/000119312513364103/d595671dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/835729/000119312513364103/d595671d8k.htm"], cash=46.25),
        _event("WCRX", "exchange", "2013-10-01", "2013-10-01", "2013-10-02",
               "Warner Chilcott 轉為 Actavis plc，每股換 0.16 股。須核實 2013 年的 ACT 發行人。",
               ["https://www.sec.gov/Archives/edgar/data/1578845/000119312513387996/d604486dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/1578845/000119312513387996/d604486d8k12g3.htm"], successor="ACT", ratio=.16),
        _event("MOLX~201312", "cash", "2013-12-09", "2013-12-09", "2013-12-10",
               "Molex 最終現金條款為 38.68 美元，已含 0.18 美元合併對價調整，不另加股息。",
               ["https://www.sec.gov/Archives/edgar/data/67472/000110465913088986/a13-25556_2ex99d1.htm",
                "https://www.sec.gov/Archives/edgar/data/67472/000110465913088986/a13-25556_28k.htm"], cash=38.68),
        _event("LIFE~201402", "cash", "2014-02-03", "2014-02-03", "2014-02-04",
               "Thermo Fisher 完成收購 Life Technologies，按公告中的未四捨五入金額計算。",
               ["https://www.sec.gov/Archives/edgar/data/97745/000119312514033491/d655739dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/97745/000119312514033491/0001193125-14-033491-index.htm"], published_et="20:55:34", cash=76.1311786),
        _event("BEAM~201404", "cash", "2014-04-30", "2014-05-01", "2014-05-02",
               "Beam 美國文件列 4 月 30 日完成。保守採 Suntory 5 月 1 日公告後的下一個開盤。",
               ["https://www.suntory.com/news/2014.html",
                "https://www.sec.gov/Archives/edgar/data/789073/000119312514172826/d720280d8k.htm"], cash=83.50),
        _event("LSI~201405", "cash", "2014-05-06", "2014-05-06", "2014-05-07",
               "Avago 完成收購 LSI，每股現金 11.15 美元。",
               ["https://www.sec.gov/Archives/edgar/data/1441634/000119312514185146/d722887dex991.htm"], cash=11.15),
        _event("NIHD", "halt", "2014-09-25", "2014-09-18", "2014-09-25",
               "公司披露 Nasdaq 停牌通知且不擬申訴。暫停買賣，不轉往場外市場，也不假設破產回收為零。",
               ["https://www.sec.gov/Archives/edgar/data/1037016/000103701614000054/form8-k091814.htm",
                "https://www.sec.gov/Archives/edgar/data/1037016/000103701615000007/nihd-12312014x10k.htm"], last_trade="2014-09-24"),
        _event("NIHD", "delist", "2014-11-06", "2014-10-27", "2014-11-06",
               "Nasdaq 正式除牌。場外代號及其後重整不視為原股的可連續成交報價，凍結。",
               ["https://www.sec.gov/Archives/edgar/data/1354457/000135445714000176/nihddelistreason.txt"]),
        _event("CPWR~201412", "cash", "2014-12-15", "2014-12-16", "2014-12-17",
               "採 Compuware 8-K 的每股確切現金額，不重算此前分拆的 Covisint 股份，不按新聞約數入帳。",
               ["https://www.sec.gov/Archives/edgar/data/859014/000114036114045515/form8k.htm",
                "https://www.sec.gov/Archives/edgar/data/859014/000114036114045515/ex99_1.htm"], last_trade="2014-12-15", cash=10.389188),
        _event("SWY~201501", "delist", "2015-01-30", "2015-01-30", "2015-02-02",
               "Safeway 另有 PDC 及 Casa Ley 或有權益。欠缺完整結算資料，不能只計現金部分。",
               ["https://www.sec.gov/Archives/edgar/data/86144/000119312515027415/d861016dex991.htm"]),
        _event("IGT~201504", "exchange", "2015-04-07", "2015-04-07", "2015-04-08",
               "舊 IGT 轉為英國 International Game Technology PLC。每股收 14.3396 美元及 0.1819 股。",
               ["https://www.sec.gov/Archives/edgar/data/1619762/000110465915026211/a15-8739_1ex99d1.htm",
                "https://www.sec.gov/Archives/edgar/data/353944/000110465915025577/a15-8486_1ex99d1.htm",
                "https://www.sec.gov/Archives/edgar/data/1619762/000110465915038726/a15-10386_120f.htm"], successor="IGT", ratio=.1819, cash=14.3396),
        _event("TEG~201506", "exchange", "2015-06-29", "2015-06-29", "2015-06-30",
               "Integrys 於翌日開盤前停牌。每股收 18.58 美元及 1.128 股 WEC Energy Group。",
               ["https://www.sec.gov/Archives/edgar/data/783325/000110465915048374/a15-14883_1ex99d1.htm",
                "https://www.sec.gov/Archives/edgar/data/783325/000110465915048374/a15-14883_18k.htm"], successor="WEC", ratio=1.128, cash=18.58),
        _event("MWV~201507", "exchange", "2015-07-01", "2015-07-01", "2015-07-02",
               "MeadWestvaco 與 RockTenn 合併。MWV 每股換 0.78 股 WestRock。",
               ["https://www.sec.gov/Archives/edgar/data/1636023/000095015715000750/ex99-1.htm",
                "https://www.sec.gov/Archives/edgar/data/1159297/000095015715000752/form8-k.htm"], successor="WRK", ratio=.78),
        _event("PLL~201508", "cash", "2015-08-31", "2015-08-31", "2015-09-01",
               "Danaher 宣布完成 Pall 收購，每股 127.20 美元。",
               ["https://investors.danaher.com/2015-08-31-Danaher-Completes-Acquisition-Of-Pall-Corporation",
                "https://www.sec.gov/Archives/edgar/data/75829/000094787115000588/ss447337_8k.htm"], cash=127.20),
        _event("SIAL~201511", "cash", "2015-11-18", "2015-11-19", "2015-11-20",
               "Sigma-Aldrich 於 18 日完成收購，採 SEC 已收取明列每股 140 美元的文件後才入帳。",
               ["https://www.sec.gov/Archives/edgar/data/90185/000009018515000153/exhibita.htm",
                "https://www.sec.gov/Archives/edgar/data/90185/000009018515000153/0000090185-15-000153-index.htm",
                "https://www.sec.gov/Archives/edgar/data/90185/000119312515380282/d38153d8k.htm",
                "https://www.sec.gov/Archives/edgar/data/90185/000119312514347715/d792539dex991.htm"], published_et="16:00:18", cash=140.),
        _event("ALTR~201512", "cash", "2015-12-28", "2015-12-28", "2015-12-29",
               "Intel 完成 Altera 收購，每股 54 美元。",
               ["https://download.intel.com/newsroom/2021/archive/2015-12-28-news-releases-intel-completes-acquisition-of-altera.pdf#page=1",
                "https://www.sec.gov/Archives/edgar/data/768251/000119312515414631/d102231d8k.htm"], cash=54.),
        _event("SE~201702", "exchange", "2017-02-27", "2017-02-27", "2017-02-28",
               "Spectra Energy 於 27 日開盤起暫停交易，按 Enbridge 完成公告的下一個開盤確認換股。",
               ["https://www.sec.gov/Archives/edgar/data/1373835/000119312517057856/d338638dex991.htm",
                "https://www.sec.gov/Archives/edgar/data/1394074/000119312517057880/d264789d8k.htm"], last_trade="2017-02-24", successor="ENB", ratio=.984),
        _event("WFM~201708", "cash", "2017-08-28", "2017-08-28", "2017-08-29",
               "Nasdaq 確認 Amazon 收購 Whole Foods Market，每股 42 美元。",
               ["https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2017-10"], cash=42.),
        _event("DOW~201708", "exchange", "2017-08-31", "2017-09-01", "2017-09-01",
               "原 Dow Chemical 每股換一股 DowDuPont。末次交易 8 月 31 日，9 月 1 日公布完成。",
               ["https://www.prnewswire.com/news-releases/dowdupont-merger-successfully-completed-300512741.html",
                "https://www.sec.gov/Archives/edgar/data/1666700/000119312517274834/d426905dex991.htm"], published_et="06:30:00", last_trade="2017-08-31", successor="DWDP", ratio=1.),
        _event("SPLS~201709", "cash", "2017-09-12", "2017-09-12", "2017-09-13",
               "Nasdaq 確認 Staples 私有化完成，每股 10.25 美元。",
               ["https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2017-18"], cash=10.25),
    ]


def catalog():
    """Fresh JSON-safe evidence. Metadata rows never become trading events."""
    rows = sorted(_recent() + _earlier(), key=lambda row: (row["effective"], row["id"]))
    return rows


def calendar(names, days, *, conditional=False):
    """Only exact eligible session dates and exact predecessor identities.

    The conditional clock starts at the first admissible accounting open. Count
    subsequent supplied exchange sessions, never weekends or an inferred later
    sample. A missing delivery date leaves the entitlement locked. No disclosure
    can trigger a new position, authorize an order or fill a missing quote.
    """
    if isinstance(names, str) or isinstance(days, str) or type(conditional) is not bool:
        raise ValueError("請提供股票清單、交易日序列及明確的條件情境選項。")
    universe, sessions = set(names), list(days)
    if (not all(map(name, universe)) or not all(map(stamp, sessions))
            or any(left >= right for left, right in zip(sessions, sessions[1:]))):
        raise ValueError("股票代號須保留原識別碼，交易日須為不重複的遞增 ISO 日期。")
    index = {day: i for i, day in enumerate(sessions)}
    out = {}
    for row in catalog():
        day = row["effective"]
        if row.get("metadata_only") or row["symbol"] not in universe or day not in index:
            continue
        if (not row["confirmed"] or row["legal_effective"] > day or not known_at_open(row, day)
                or (row["known_on"] == day and row["published_et"] is None)):
            raise ValueError("權益公告時間或生效日期無法核實。")
        row["conditional"] = conditional
        if row["kind"] in ("cash", "exchange"):
            row["settlement_assumption"] = (
                "假設可核實的入帳開盤後，第 5 個交易日現金可用，第 2 個交易日換股可賣。期內不足則凍結。"
                if conditional else "沒有券商交付證明。已確定的權益獨立列示，禁止再投資及出售待交付股份。"
            )
            for field, lag in (("available_on", 5), ("tradable_on", 2)):
                candidate = index[day] + lag
                if field in row and conditional and candidate < len(sessions):
                    row[field] = sessions[candidate]
        out.setdefault(day, []).append(row)
    return out
