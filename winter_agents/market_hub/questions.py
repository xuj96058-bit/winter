"""Local-only market questions routed through the standard department evidence path."""

import re
from datetime import UTC, datetime

from . import client


def parse(text):
    text = re.sub(r"(?i)(?:market\s+hub|(?:金融)?數據中心|(?:金融)?数据中心)", " ", text)
    from .unified import parse_extra
    extra = parse_extra(text)
    if extra:
        return extra
    p = {}
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", text)
    if dates:
        p["end"] = max(dates)
        if len(dates) > 1:
            p["start"] = min(dates)
    text = re.sub(r"\d{4}-\d{2}-\d{2}", " ", text)
    requested_minutes = re.findall(
        r"(?<![A-Za-z0-9.])(\d+)\s*(?:分(?:鐘|钟)?|m(?:in(?:utes?)?)?\b)", text, re.I
    )
    if requested_minutes and (
        len(set(requested_minutes)) > 1 or requested_minutes[0] not in ("1", "5", "30")
    ):
        raise ValueError("美股分時請指定一種週期，可選 1、5 或 30 分鐘。 / Choose 1, 5 or 30 minutes.")
    if re.search(r"(?<![0-9])[0-9]{6}[.](?:SH|SS|SZ|BJ)\b", text, re.I):
        raise ValueError("請指定美股或港股代號。 / US or HK ticker required.")
    if re.search(r"13\s*F", text, re.I):
        m = re.search(r"(?<!\d)([0-9]{1,10})(?![0-9Ff])", re.sub("13\\s*f", " ", text, flags=re.I))
        if not m:
            name = re.search(r"(?:機構|机构|manager)\s*[：:]?\s*([A-Za-z][\w& .,-]{1,70})", text, re.I)
            if name:
                return dict(p, table="manager_lookup", manager=name[1].strip())
            raise ValueError("請提供機構 CIK 或輸入 13F 機構 Berkshire。 / Supply a CIK or manager name.")
        return dict(
            p,
            table=(
                "manager_changes" if re.search(r"變|变|增減|加減|changes?", text, re.I) else "checks13f"
            ),
            symbol=m[1],
        )
    is_index = re.search(
        r"(?<![A-Za-z])(?:NDX|SPX)(?![A-Za-z])|NASDAQ\s*100|S\s*&\s*P\s*500|納指|标普|標普|成分", text, re.I
    )
    if is_index:
        which = "SPX" if re.search(r"SPX|500|标普|標普", text, re.I) else "NDX"
        typ = "roster_diff" if re.search("差異|差异|比較|compare", text, re.I) else "roster"
        if re.search("覆蓋|覆盖|coverage", text, re.I):
            typ = "roster_coverage"
        elif re.search("收市|股價|股价|價格|价格|prices?", text, re.I):
            typ = "roster_prices"
        if typ != "roster_diff":
            p["provider"] = "th" if re.search(r"\bth\b|thuningxu", text, re.I) else "auto"
        from .members_meta import ENDS

        if typ in ("roster", "roster_diff"):
            p.setdefault("end", ENDS[p.get("provider", "th")])
        elif p.get("end") and typ == "roster_prices":
            p.setdefault("start", p["end"])
        return dict(p, table=typ, index=which)
    if re.search(r"Form\s*4", text, re.I):
        issuer = re.search(r"\bCIK\s*[:：]?\s*([0-9]{1,10})(?![0-9])", text, re.I)
        if issuer:
            return dict(p, table="insiders", issuer_cik=issuer[1])
    text = re.sub(
        r"(?<![A-Za-z0-9.])(?:HK\.([0-9]{1,5})|([0-9]{1,5})\.HK)(?![A-Za-z0-9.])",
        lambda m: str(int(m[1] or m[2])).zfill(4) + ".HK",
        text,
        flags=re.I,
    )
    requested = None
    for pattern, table in [
        (r"Form\s*4|內部人|内部人|insiders?", "insiders"),
        (r"各來源|報價來源|各来源|最新報價|最新报价|price sources|quotes?", "price_sources"),
        (r"新浪比較|比對日線|收市比較|sina check", "us_sina_checks"),
        (r"新浪|sina", "us_sina"),
        (r"退市|下市|除牌|former issuer|delist", "former_issuers"),
        (r"雙源覆核|双源复核|paired bars", "us_pair_checks"),
        (r"覆核|覆蓋|覆盖|缺口|缺漏|coverage", "intraday_coverage"),
        (r"30\s*(?:分|m)", "us_sip_30m"),
        (r"5\s*(?:分|m)", "us_sip_5m"),
        (r"1\s*(?:分|m)|分鐘|分钟", "us_sip_1m"),
        (r"營收|营收|收入|revenue", "fundamentals"),
        (r"盈利|淨利|净利|net income", "fundamentals"),
        (r"財報|财报|基本面|fundamentals?", "fundamentals"),
        (r"歷史|历史|history", "us_history"),
    ]:
        if re.search(pattern, text, re.I):
            requested = table
            if table == "fundamentals":
                if "revenue" in pattern:
                    p["metric"] = "revenue"
                if "net income" in pattern:
                    p["metric"] = "net_income"
                if re.search("季|quarter", text, re.I):
                    p["quarters"] = 1
                elif re.search("全年|年報|annual", text, re.I):
                    p["quarters"] = 4
            break
    candidate = re.findall(
        r"(?<![A-Za-z0-9.])(?:[0-9]{4,5}\.HK|(?:US\.)?[A-Z]{1,6}(?:[-.][A-Z])?(?:~[0-9]{6})?)(?![A-Za-z0-9.])",
        text.upper(),
    )
    skip = {
        "FORM",
        "NET",
        "INCOME",
        "CHECK",
        "DAILY",
        "THE",
        "FOR",
        "SHOW",
        "OF",
        "GET",
        "PRICES",
        "QUERY",
        "USD",
        "HKD",
        "FROM",
        "TO",
        "CLOSE",
        "PRICE",
        "US",
        "HK",
        "LATEST",
        "QUOTE",
        "QUOTES",
        "AS",
        "YTD",
        "ANNUAL",
        "ISSUER",
        "FORMER",
        "DELIST",
        "COVER",
        "AND",
        "HUB",
        "QTR",
        "LAST",
        "ON",
        "SINA",
        "PAIRED",
        "BARS",
        "MIN",
        "MINS",
    }
    if requested_minutes:
        skip.add("M")
    tickers = [v for v in candidate if v not in skip]
    if not tickers and candidate and candidate[0] in {"ON", "NET", "FOR", "AS", "IT", "NOW", "ALL"}:
        tickers = [candidate[0]]
    if len(set(tickers)) != 1:
        raise ValueError(
            "請指定一個代號，例如「數據中心 AAPL 季度營收」。 / Supply a ticker or a JSON query."
        )
    symbol = tickers[0]
    if requested == "insiders" and re.search(r"代號對照|代號核對|代号对照|ticker history", text, re.I):
        requested = "issuer_lookup"
    if symbol.endswith(".HK"):
        if requested in (None, "us_history"):
            requested = "hk_prices"
        elif requested == "us_sina":
            requested = "ak_daily"
        elif requested == "us_sina_checks" or requested == "us_pair_checks":
            requested = "hk_review"
        elif requested == "intraday_coverage":
            requested = "hk_coverage"
        elif requested not in ("price_sources",):
            raise ValueError(
                "這項查詢只提供美股資料。港股可查日線、來源比較及覆蓋。 / This dataset is US-only."
            )
    if requested in ("us_sip_1m", "us_sip_30m"):
        p["session"] = "rth"
    if requested is None:
        requested = (
            "us_current" if re.search(r"日線|日线|daily|收市|close", text, re.I) else "price_sources"
        )
    return dict(p, table=requested, symbol=symbol)


def calculate(text, inputs, job, t):
    from . import unified
    p = dict(inputs or parse(text))
    if "table" not in p or type(p.get("limit", 5)) != int or not 1 <= p.get("limit", 5) <= 100:
        raise ValueError("每次最多查 100 筆。 / Use 1 to 100 rows.")
    extended = p["table"] in unified.EXTRA
    p.setdefault("limit", 100 if p["table"] in unified.SPECIAL else 5)
    day = min(str(job["as_of"])[:10], str(datetime.now(UTC).date()))
    if max(p.get("end", ""), p.get("cutoff", "")) > day:
        raise ValueError("超過本題截止日期。 / Beyond this task’s research cutoff.")
    p.setdefault("cutoff", p.get("end", day))
    if job.get("options", {}).get("research_mode") == "archive" or (extended and p["table"] != "source_catalog"):
        from ..equity import _cutoff

        stamp = _cutoff(job["as_of"]).astimezone(UTC)
        if extended:
            p["cutoff"] = min(p["cutoff"], stamp.date().isoformat())
        p["known_at"] = min(stamp, datetime.now(UTC)).isoformat()
    result = client.query(**p)
    rows = result["rows"]
    if not rows:
        if extended and p.get("keyword"):
            raise ValueError("在指定截止時間前可讀的本機資料中未見關鍵字，未進行外部查詢。")
        if p["table"] in unified.supplement.KEYS:
            raise ValueError("本機未見這項快照。請在「設定 → 金融數據中心 → 補查缺項」核對免費額度。對話不會消耗點數。")
        if p["table"] == "analyst_ratings":
            raise ValueError("未見 Yahoo 評級快照。可另查「評級共識」或到「補查缺項」按需取得最新共識。")
        if p["table"] != "roster_diff":
            raise ValueError("這個日期及代號沒有可用紀錄。 / No records for this date or identifier.")
    source = "Winter · " + ", ".join(result["inputs"])
    desc = (
        t("本機金融數據", "Local market data")
        + " · "
        + p["table"]
        + " · "
        + str(len(rows))
        + t(" 筆", " rows")
    )
    if result["truncated"]:
        desc += t("（只顯示部分）", " (partial)")
    desc += " · " + t("截止日 ", "Cutoff ") + result["cutoff"]
    if extended:
        desc += "\n\n" + t("只查本機，僅供研究。", "Local reads only. Research use.")
        if p["table"] == "source_catalog":
            desc += t(" 下列為延伸資料，完整目錄見查詢明細。", " Extended sources below. Full catalog in details.")
            shown = [r for r in rows if r["section"] != "金融數據中心"]
            lines = [f'{r["label"]} · {r["rows"]} · {r["end"]} · {r["status"]}' for r in shown]
        elif p["table"] == "research_overview":
            lines = [f'{r["label"]} · {r["status"]} {r["day"]} {r["preview"][:100]}' for r in rows]
        else:
            lines = [f'{r["symbol"]} · {r["day"]} · {r["provider"]} · {unified.describe(r)}' for r in rows[:5]]
            if rows[0].get("basis"):
                lines.append(rows[0]["basis"])
        lines += [msg for msg in result["notices"] if msg.startswith("僅檢索")]
        for line in lines:
            desc += "\n\n" + chr(96) + " ".join(line.replace(chr(96), "").split()) + chr(96)
        return desc, result, p, source, result["id"]
    desc += "\n\n" + t("歷史重建，僅供研究。", "Historical reconstruction for research only.")
    if rows:
        fields = [
            "day",
            "symbol",
            "cik",
            "metric",
            "amount",
            "unit",
            "quarters",
            "filed_at",
            "filing_day",
            "code",
            "shares",
            "price",
            "index_id",
            "provider",
            "issue_id",
            "members",
            "priced",
            "percent_priced",
            "cusip",
            "share_change",
            "change_type",
            "time_utc",
            "open",
            "close",
            "volume",
            "status",
            "scale_check",
            "agrees",
            "currency",
            "quoted_price",
            "adjusted_close",
            "calendar_days_old",
            "sina_close",
            "winter_close",
            "gap_bps",
            "notice",
            "last_price",
            "matched",
            "paired",
            "expected5",
            "max_close_bps",
            "max_return_bps",
            "manager",
            "issuer",
            "security",
            "filings",
            "transactions",
            "owners",
        ]
        for row in rows[:3]:
            summary = " · ".join(k + " " + str(row[k])[:38] for k in fields if row.get(k) is not None)
            if summary:
                desc += (
                    "\n\n"
                    + "\x60"
                    + summary.replace("\x60", "").replace("\n", " ").replace("\r", " ")
                    + "\x60"
                )
    return desc, result, p, source, result["id"]
