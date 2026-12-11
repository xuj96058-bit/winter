"""Point-in-time US issuer fundamentals through PtData's public read-only MCP."""
from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
import math
from pathlib import Path
import re
from threading import Lock
import time
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .investment_primary_sources import _timestamp

ENDPOINT = "https://api.ptdata.io/mcp"
PROVIDER = "PtData MCP · SEC EDGAR"
NAMES = {name: name for name in ("revenue", "gross_profit", "operating_income", "net_income", "operating_cash_flow")}
NAMES["diluted_eps"] = "eps_diluted"
MARGINS = {"gross_margin": "gross_profit", "operating_margin": "operating_income", "net_margin": "net_income"}
TOOLS = {"get_filing_metadata", "get_fundamentals"}
_CACHE = OrderedDict()
_LOCK = Lock()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _Client:
    def __init__(self):
        self.session = None
        self.ready = False
        self.serial = 0
        self.deadline = time.monotonic() + 24
        self.opener = build_opener(_NoRedirect())

    def _post(self, method, params):
        self.serial += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        notification = method.startswith("notifications/")
        if not notification:
            payload["id"] = self.serial
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "User-Agent": "Winter-Filing-Research/1"}
        if method != "initialize":
            headers["MCP-Protocol-Version"] = "2025-03-26"
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        timeout = min(7, self.deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("mcp_time_limit")
        request = Request(ENDPOINT, data=json.dumps(payload).encode(), headers=headers)
        with self.opener.open(request, timeout=timeout) as response:
            if method == "initialize":
                token = response.headers.get("Mcp-Session-Id")
                if token and not re.fullmatch(r"[!-~]{1,256}", token):
                    raise ValueError("mcp_invalid_session")
                self.session = token
            content_type = response.headers.get_content_type()
            body = response.read(1750001)
        if len(body) > 1750000:
            raise ValueError("mcp_size_limit")
        if notification:
            return
        if content_type == "application/json":
            packets = [json.loads(body)]
        elif content_type == "text/event-stream":
            packets = []
            for event in body.decode("utf-8").replace("\r\n", "\n").split("\n\n"):
                lines = [line[5:].lstrip(" ") for line in event.splitlines() if line.startswith("data:")]
                if lines:
                    packets.append(json.loads("\n".join(lines)))
        else:
            raise ValueError("mcp_invalid_content_type")
        matching = [msg for msg in packets if isinstance(msg, dict) and msg.get("jsonrpc") == "2.0"
                    and type(msg.get("id")) is int and msg["id"] == self.serial]
        if len(matching) != 1 or "error" in matching[0] or not isinstance(matching[0].get("result"), dict):
            raise ValueError("mcp_response_mismatch")
        return matching[0]["result"]

    def call(self, name, args):
        if name not in TOOLS:
            raise ValueError("mcp_tool_unavailable")
        key = name, json.dumps(args, sort_keys=True)
        with _LOCK:
            saved = _CACHE.get(key)
            if saved and time.monotonic() < saved[0]:
                _CACHE.move_to_end(key)
                return saved[1]
        if not self.ready:
            hello = self._post("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                               "clientInfo": {"name": "winter", "version": "1"}})
            if hello.get("protocolVersion") != "2025-03-26" or hello.get("serverInfo", {}).get("name") != "ptdata":
                raise ValueError("mcp_server_mismatch")
            self._post("notifications/initialized", {})
            names = {tool.get("name") for tool in self._post("tools/list", {}).get("tools", [])}
            if not TOOLS.issubset(names):
                raise ValueError("mcp_tools_changed")
            self.ready = True
        reply = self._post("tools/call", {"name": name, "arguments": args})
        if reply.get("isError") or not isinstance(reply.get("structuredContent"), dict):
            raise ValueError("mcp_tool_rejected")
        data = reply["structuredContent"]
        if data.get("ticker") != args["ticker"] or data.get("as_of_date") != args["as_of_date"]:
            raise ValueError("mcp_query_mismatch")
        with _LOCK:
            _CACHE[key] = (time.monotonic() + 300, data)
            if len(_CACHE) > 48:
                _CACHE.popitem(last=False)
        return data


@lru_cache(maxsize=1)
def _issuer_ciks():
    # The accession prefix can identify a filing agent, not the company.
    folder = Path(__file__).resolve().parents[2]
    for path in (folder / "modules/news/data/sec_universe.json", folder / "modules/news/config/sec_universe.json",
                 folder.parent / "config/sec_universe.json"):
        if path.is_file():
            content = json.loads(path.read_text(encoding="utf-8"))
            if content.get("mapping_source") == "https://www.sec.gov/files/company_tickers.json":
                return {r["symbol"]: int(r["cik"]) for r in content["members"] if re.fullmatch(r"\d{1,10}", str(r.get("cik")))}
    return {}


def _directory(payload, cik, cutoff):
    filings, notices = {}, []
    for row in payload.get("filings", []):
        form = row.get("form_type")
        if form not in ("10-Q", "10-K", "10-Q/A", "10-K/A", "8-K"):
            continue
        accession = row.get("accession_number", "")
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
            continue
        stamp = row.get("acceptance_datetime")
        try:
            accepted = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            end = date.fromisoformat(row["period_of_report"])
            filed = date.fromisoformat(row["filing_date"])
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if accepted.tzinfo is None or accepted > cutoff or end > filed:
            continue
        accepted = accepted.astimezone(timezone.utc)
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm"
        record = dict(accession=accession, form=form, end=end.isoformat(), accepted_at=accepted.isoformat(),
                      filed=filed.isoformat(), url=url)
        if form == "8-K":
            notices.append(record)
        else:
            filings[accession] = record
    return filings, notices


def _coordinate(filings, anchor):
    from .filing_financials import _boundaries

    quarter_start, year_start = _boundaries(filings, anchor["end"])
    if not quarter_start or not year_start:
        return None
    ends = sorted({r["end"] for r in filings.values() if year_start <= r["end"] <= anchor["end"]})
    previous = date.fromisoformat(year_start) - timedelta(days=1)
    for end in map(date.fromisoformat, ends):
        if not 70 <= (end - previous).days <= 110:
            return None
        previous = end
    n = len(ends)
    if not 1 <= n <= 4 or (n == 4) != anchor["form"].startswith("10-K"):
        return None
    return n, quarter_start, year_start


def _operand(filing, tag, start, value):
    return {**{k: filing[k] for k in ("accession", "accepted_at", "url", "form")},
            "filed_on": filing["filed"], "tag": "PtData." + tag, "start": start, "end": filing["end"], "value": value}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _observations(info, name, filings, anchor, coordinate, cutoff, fy):
    from .filing_financials import _observation

    n, start, year_start = coordinate
    unit = "USD/shares" if name == "eps_diluted" else "USD"
    if (not isinstance(info, dict) or info.get("source_accession") != anchor["accession"]
            or info.get("fiscal_year") != fy or info.get("fiscal_period") != f"Q{n}"
            or info.get("unit") != unit or not _number(info.get("value"))
            or _timestamp(info["knowledge_from"]) > cutoff):
        return {}
    value = info["value"]
    if info.get("provenance") == "xbrl":
        obs = _observation(start, anchor["end"], value, [_operand(anchor, name, start, value)])
        return {"quarter": obs, **({"fiscal_ytd": obs} if n == 1 else {})}
    formula = info.get("derivation") or {}
    if (info.get("provenance") != "derived" or name == "eps_diluted" or n not in (2, 3, 4)
            or formula.get("method") != "ytd_minus_prior_ytd" or len(formula.get("inputs", [])) != 2):
        return {}
    operands = {}
    for item in formula["inputs"]:
        filing = filings.get(item.get("accession"))
        amount = item.get("value")
        if (not filing or not _number(amount) or _timestamp(item["knowledge_from"]) > cutoff
                or filing["accepted_at"] > anchor["accepted_at"]):
            return {}
        operands[item.get("fiscal_period")] = _operand(filing, name, year_start, amount)
    current = operands.get(f"YTD{n * 3}") or (operands.get("FY") if n == 4 else None)
    prior = operands.get("Q1" if n == 2 else f"YTD{(n - 1) * 3}")
    prev_end = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
    if (not prior or not current or prior["end"] != prev_end or current["accession"] != anchor["accession"]
            or not math.isclose(current["value"] - prior["value"], value, rel_tol=1e-12, abs_tol=1e-7)):
        return {}
    expr = f"{current['value']} - {prior['value']}"
    return {"quarter": _observation(start, anchor["end"], value, [current, prior], expr),
            "fiscal_ytd": _observation(year_start, anchor["end"], current["value"], [current])}


def _period(client, symbol, filings, anchor, requested, cutoff):
    coordinate = _coordinate(filings, anchor)
    if not coordinate:
        return {}
    from .filing_financials import _observation

    n, _, year_start = coordinate
    # Fiscal naming conventions vary. The returned accession (not the guessed
    # label) binds a candidate to this exact quarter. Never mix fiscal years.
    year = (date.fromisoformat(year_start) + timedelta(days=364)).year
    needed = set(requested).intersection(NAMES)
    for metric in requested:
        if metric in MARGINS:
            needed.update(("revenue", MARGINS[metric]))
    names = sorted(NAMES[m] for m in needed)
    if not names:
        return {}
    collected = {}
    for fy in (year, year - 1, year + 1):
        args = {"ticker": symbol, "as_of_date": cutoff.date().isoformat(), "metrics": names, "fiscal_year": fy,
                "fiscal_period": f"Q{n}"}
        data = client.call("get_fundamentals", args).get("metrics", {})
        for metric in needed:
            ticks = _observations(data.get(NAMES[metric]), NAMES[metric], filings, anchor, coordinate, cutoff, fy)
            if ticks:
                collected[metric] = ticks
        if collected:
            break
    for metric in set(requested).intersection(MARGINS):
        for key, profit in collected.get(MARGINS[metric], {}).items():
            sales = collected.get("revenue", {}).get(key)
            if sales and sales["value"] != 0 and (profit["start"], profit["end"]) == (sales["start"], sales["end"]):
                val = round(100 * profit["value"] / sales["value"], 4)
                expr = f"100 * ({profit.get('formula', profit['value'])}) / ({sales.get('formula', sales['value'])})"
                collected.setdefault(metric, {})[key] = _observation(profit["start"], profit["end"], val, profit["sources"] + sales["sources"], expr)
    return collected


def fetch_mcp_financials(symbol, as_of=None, *, metrics=None, period_end=None, client=None):
    from .filing_financials import DEFAULT_METRICS, _comparison

    docs, issues = [], []
    try:
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", symbol):
            raise ValueError("invalid_symbol")
        cutoff = _timestamp(as_of) if as_of else datetime.now(timezone.utc)
        now = datetime.now(timezone.utc)
        cutoff = min(cutoff, now)
        if period_end:
            date.fromisoformat(period_end)
        requested = list(dict.fromkeys(metrics or DEFAULT_METRICS))
        cik = _issuer_ciks().get(symbol) or _issuer_ciks().get(symbol.replace(".", "-"))
        if not cik:
            raise ValueError("mcp_issuer_cik_not_verified")
        client = client or _Client()
        args = {"ticker": symbol, "as_of_date": cutoff.date().isoformat()}
        filings, notices = _directory(client.call("get_filing_metadata", args), cik, cutoff)
        eligible = [f for f in filings.values() if period_end is None or f["end"] == period_end]
        if not eligible:
            raise ValueError("mcp_period_unavailable")
        anchor = max(eligible, key=lambda r: (r["end"], r["accepted_at"]))
        if not period_end:
            if (cutoff.date() - date.fromisoformat(anchor["end"])).days > 170:
                raise ValueError("mcp_last_filing_stale")
            notices = [r for r in notices if r["accepted_at"] > anchor["accepted_at"] and r["end"] > anchor["end"]]
            if notices:
                issues.append("mcp_newer_8k_check_issuer_earnings " + max(notices, key=lambda r: r["accepted_at"])["url"])
        archived_cutoff = _timestamp(anchor["accepted_at"])
        current = _period(client, symbol, filings, anchor, requested, archived_cutoff)
        last_year = [f for f in filings.values() if f["accepted_at"] <= anchor["accepted_at"] and
                     355 <= (date.fromisoformat(anchor["end"]) - date.fromisoformat(f["end"])).days <= 375]
        prior = {}
        if current and last_year:
            old = max(last_year, key=lambda r: (r["end"], r["accepted_at"]))
            try:
                prior = _period(client, symbol, filings, old, requested, _timestamp(old["accepted_at"]))
            except (OSError, ValueError, KeyError, TypeError):
                issues.append("mcp_comparison_unavailable")
        for metric in requested:
            rows = dict(current.get(metric, {}))
            if not rows:
                issues.append("mcp_missing_" + metric)
                continue
            yoy = {}
            for key, prior_key in (("quarter", "prior_year_quarter"), ("fiscal_ytd", "prior_year_ytd")):
                before = prior.get(metric, {}).get(key)
                if key in rows and before:
                    rows[prior_key] = before
                    change = _comparison(rows[key], before, metric in MARGINS)
                    if change:
                        yoy[key] = change
            if "prior_year_quarter" not in rows:
                issues.append("mcp_prior_quarter_unavailable_" + metric)
            unit = "%" if metric in MARGINS else "USD/shares" if metric == "diluted_eps" else "USD"
            summary = "\n".join(f"{key} ({r['start']} to {r['end']}): {r['value']} {unit}" +
                                (f" = {r['formula']}" if r.get("formula") else "") +
                                (f"; YoY {yoy[key]['value']:+g}{yoy[key]['unit']}" if key in yoy else "")
                                for key, r in rows.items())
            data = dict(symbol=symbol, metric=metric, unit=unit, report_end=anchor["end"], periods=rows,
                        yoy=yoy, summary=summary)
            docs.append(dict(title=f"{symbol} · {metric} · PtData MCP · SEC {anchor['form']} · {anchor['end']}",
                             provider=PROVIDER, url=anchor["url"], content_scope="official_filing_financials",
                             available_at=anchor["accepted_at"], data=data))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        code = str(exc)
        issues.append(code if re.fullmatch(r"(?:mcp_|invalid_)[a-z_]{1,70}", code) else "mcp_financials_unavailable")
    return {"status": ("partial" if issues else "ok") if docs else "unavailable", "documents": docs, "diagnostics": issues}
