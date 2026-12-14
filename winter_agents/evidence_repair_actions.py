"""Documented corporate actions and Nasdaq halt receipts for the NDX repair case."""
from __future__ import annotations

from datetime import datetime
import html
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

import pandas as pd

from .evidence_repair import SNDK_EVENT, digest, _write


BASE = "https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA"
RSS = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts&haltdate="
NS = "{http://www.nasdaqtrader.com/}"
AZN = "https://www.sec.gov/Archives/edgar/data/901832/000165495426000464/a4875p.htm"
NOTICES = {
    "2025-373": dict(symbol="ANSS", action="merger", issue="03662Q105", alert_date="2025-07-15",
                     last_trade="2025-07-16", halted_session="2025-07-17", suspension="2025-07-18",
                     cash_usd=199.91, successor="SNPS", new_shares=.3399,
                     evidence=["03662Q105","Symbol: ANSS","Last Trading Date: July 16, 2025",
                               "July 18, 2025","July 17th","$199.91","0.3399","Synopsys"]),
    "2026-545": dict(symbol="EA", action="merger", issue="285512109", alert_date="2026-07-31",
                     last_trade="2026-08-04", suspension="2026-08-05", cash_usd=210.0,
                     evidence=["285512109","Symbol: EA","Last Trading Date: August 4, 2026",
                               "August 5, 2026","$210"]),
    "2026-710": dict(symbol="WBD", action="merger", issue="934423104", alert_date="2026-10-01",
                     last_trade="2026-10-05", halted_session="2026-10-06", suspension="2026-10-07",
                     cash_usd=31.01666668, outside_window=True,
                     evidence=["934423104","Symbol: WBD","Last Trading Date: October 5, 2026",
                               "October 6th","October 7, 2026","$31.01666668"]),
    "2026-296": dict(symbol="TRI", action="consolidation", issue="884903808", new_issue="884903881",
                     alert_date="2026-04-30", session="2026-05-04", cash_usd=1.435518, new_shares=.984560,
                     evidence=["884903808","884903881","Symbol: TRI","May 4, 2026","1.435518","0.984560"]),
    "2025-559": dict(symbol="SOLS", action="spinoff", parent="HON", when_issued="SOLSV", issue="83443Q103",
                     alert_date="2025-10-09", session="2025-10-30", new_shares=.25,
                     evidence=["83443Q103","Symbol: SOLSV","Regular Way Trading Begins: October 30, 2025",
                               "for every four shares", "(SOLS)"]),
    "2025-683": dict(symbol="VSNT", action="spinoff", parent="CMCSA", when_issued="VSNTV", issue="925283103",
                     alert_date="2025-12-12", session="2026-01-05", new_shares=.04,
                     evidence=["925283103","Symbol: VSNTV","Regular Way Trading Begins: January 5, 2026",
                               "for every twenty five shares", "(VSNT)"]),
    "2026-399": dict(symbol="HONA", action="spinoff", parent="HON", when_issued="HONAV", issue="43849R105",
                     alert_date="2026-06-10", session="2026-06-29", new_shares=.5,
                     parent_consolidation=.5, parent_new_issue="438516205",
                     evidence=["43849R105","Symbol: HONAV","Regular Way Trading Begins: June 29, 2026",
                               "for every two (2) shares", "438516205","one-for-two","HONA effective"]),
}


def _receipt(path, expected):
    item = json.loads(path.with_suffix(path.suffix+".json").read_bytes())
    if (item["url"] != expected or item["sha256"] != digest(path) or item["bytes"] != path.stat().st_size
            or path.stat().st_size > 10_000_000 or datetime.fromisoformat(item["received"]).tzinfo is None):
        raise ValueError("invalid public evidence receipt")
    return {k:item[k] for k in ("url","received","sha256")}


def corporate_actions(archive):
    result = []
    for number, event in NOTICES.items():
        path = Path(archive) / (number + ".html")
        receipt = _receipt(path, BASE+number)
        plain = " ".join(html.unescape(re.sub("<[^>]*>", " ", path.read_text(encoding="utf-8-sig"))).split())
        marker = "Equity Corporate Actions Alert #" + number.replace("-", " - ")
        alert = datetime.fromisoformat(event["alert_date"]).strftime("%B %d, %Y").replace(" 0"," ")
        if marker not in plain or alert not in plain or not all(k in plain for k in event["evidence"]):
            raise ValueError("corporate terms not matched for " + number)
        result.append(dict({k:v for k,v in event.items() if k!="evidence"}, **receipt,
                           record_type="exchange_alert_checked", precise_publication_verified=False))
    result.extend([
        dict(SNDK_EVENT, action="split", url=SNDK_EVENT["filing"], record_type="filing_reviewed",
             precise_publication_verified=False, outside_window=True),
        dict(symbol="AZN",action="identity_review",url=AZN, record_type="filing_reviewed",
             alert_date="2026-01-20", ordinary_per_ads=.5, planned_nasdaq_end="2026-01-30",
             planned_nyse_start="2026-02-02", unchanged_ticker=True, quarantine=True,
             precise_publication_verified=False)])
    return result


def halt_rows(content, day, symbol):
    """Only check for *starts* on this date. Prior or continuing halts are not disproved."""
    if len(content) > 10_000_000 or b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
        raise ValueError("unsafe receipt")
    channel = ET.fromstring(content).find("channel")
    if channel is None or channel.findtext("description") != "NASDAQ Trade Halts":
        raise ValueError("unexpected exchange feed")
    entries = channel.findall("item")
    if len(entries) != int(channel.findtext(NS+"numItems","-1")):
        raise ValueError("truncated halt feed")
    matches = []
    for item in entries:
        dt = datetime.strptime(item.findtext(NS+"HaltDate","").strip(), "%m/%d/%Y")
        if dt.date().isoformat() != day:
            raise ValueError("unexpected halt date")
        if item.findtext(NS+"IssueSymbol","").strip() == symbol:
            matches.append({f:"".join(item.findtext(NS+f,"").split())
                            for f in ("ReasonCode","HaltTime","ResumptionDate","ResumptionTradeTime")})
    return dict(count=len(entries), matching_starts=matches,
                state="reported" if matches else "no_start_found" if entries else "empty_feed")


def verify_actions(archive, out):
    archive, out = Path(archive), Path(out)
    report = pd.read_csv(out / "per-session.csv")
    gaps = report.loc[~report.all_slots]
    results = []
    for item in gaps.itertuples():
        parsed = datetime.fromisoformat(item.date)
        code = item.code.removeprefix("US.")
        path = archive / ("halt-" + parsed.strftime("%Y%m%d") + ".xml")
        summary = dict(session=item.date, symbol=code)
        if path.is_file():
            summary.update(_receipt(path, RSS+parsed.strftime("%m%d%Y")))
            summary.update(halt_rows(path.read_bytes(), item.date, code))
        else:
            summary["state"] = "not_observed"
        results.append(summary)
    evidence = dict(events=corporate_actions(archive), slot_gaps=results, point_in_time_verified=False,
                    note="No start found cannot exclude a continuing or earlier halt. No gap auto-filled.",
                    source_rules="https://classic.nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS")
    _write(out/"actions.json", evidence)
    return evidence
