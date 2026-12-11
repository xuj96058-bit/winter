"""Narrow adapter to the installed Vibe 0.1.20 research modules."""
import csv
import io
import json
from datetime import date, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def run(p):
    if version("vibe-trading-ai") != "0.1.20":
        raise ValueError("Unsupported Vibe version")
    op = p["op"]
    if op == "hypothesis":
        from src.hypotheses.registry import HypothesisRegistry
        path = Path("hypotheses.json")
        path.write_text(json.dumps(p["registry"]), encoding="utf8")
        registry = HypothesisRegistry(path)
        action, args = p["action"], p["args"]
        if action == "create":
            record = registry.create(**args)
        elif action == "update":
            record = registry.update(**args)
        elif action == "link":
            record = registry.link_backtest(**args)
        else:
            raise ValueError("Unknown hypothesis operation")
        return dict(record=record.to_dict(), registry=json.loads(path.read_bytes()))
    if op in ("sample", "verdict"):
        from src.tools.report_audit_tool import extract_data_points, render_verdict, sample_points
        if op == "verdict":
            return render_verdict(p["checks"],p["title"])
        points = extract_data_points(p["markdown"])
        return dict(total=len(points),sample=sample_points(points,seed=p["seed"]))
    if op == "event_calendar":
        import exchange_calendars as xc
        cal = xc.get_calendar("XNYS",start=p["start"],end=p["end"])
        return {d.strftime("%Y-%m-%d"):cal.session_close(d).isoformat() for d in cal.sessions}
    if op == "event":
        import pandas as pd
        from src.quantlib.eventstudy import event_study
        data = pd.DataFrame(p["returns"]).set_index("date")
        event = event_study(data[["asset"]],data["benchmark"],[("asset",p["anchor"])],
                            event_window=(0,2),estimation_window=40,estimation_gap=3,model="market_adjusted")
        if not event.events:
            raise ValueError(str(event.dropped))
        out = event.events[0]
        return dict(car_pct=100*out.car, abnormal_pct=[100*x for x in out.abnormal_returns],
                    estimation_sessions=out.fit.observations)
    if op in ("hkex", "hkex_archive"):
        from src.tools.southbound_tool import _parse_hkex_report
        day = p["query"]["date"]
        url = "https://www.hkex.com.hk/eng/csm/DailyStat/data_tab_daily_"+day.replace("-","")+"e.js"
        if op == "hkex":
            with urlopen(Request(url,headers={"User-Agent":"Winter public research/1.0"}),timeout=18) as response:
                text = response.read(350001).decode("utf-8-sig")
        else:
            text = p["source_text"]
        sections = json.loads(text[text.index("["):text.rindex("]")+1])
        if not sections or any(s["date"]!=day for s in sections):raise ValueError("HKEX date mismatch")
        south = _parse_hkex_report(text)
        if not south or south["shanghai_connect"] is None or south["shenzhen_connect"] is None:
            raise ValueError("Missing one of the Stock Connect channels")
        north={}
        for s in sections:
            if s["market"] not in ("SSE Northbound","SZSE Northbound"):continue
            for c in s["content"]:
                table=c.get("table") or {}
                if (table.get("schema") or [[]])[0][:1]==["Total Turnover"]:
                    raw=table["tr"][0]["td"][0][0]
                    north[s["market"]]=float(raw.replace(",",""))
                    break
        if len(north)!=2:raise ValueError("Missing northbound turnover")
        return dict(ok=True,source="HKEX",url=url,data=dict(trade_date=day,
                    southbound_net_buy_100m_HKD=south,northbound_turnover_million_CNY=north))
    if op == "fred":
        from src.tools.fred_macro_tool import _parse_observations
        q = p["query"]
        url = "https://fred.stlouisfed.org/graph/fredgraph.csv?" + urlencode(
            {"id":q["series"],"cosd":q["start"],"coed":q["end"]})
        req = Request(url,headers={"User-Agent":"Winter public research/1.0"})
        with urlopen(req,timeout=18) as response:
            content = response.read(500001)
        if len(content)>500000:
            raise ValueError("FRED response exceeds size limit")
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        records = [{"date":r["observation_date"],"value":r[q["series"]]} for r in reader]
        points = [r for r in _parse_observations({"observations":records})
                  if q["start"]<=r["date"]<=q["end"]]
        if not any(r["value"] is not None for r in points):
            raise ValueError("No released observations in requested period")
        return dict(ok=True,source="FRED",url=url,data=dict(observations=points),vintage="retrieval")
    if op == "13f":
        from src.tools.institutional_holdings_tool import InstitutionalHoldingsTool
        return json.loads(InstitutionalHoldingsTool().execute(mode="manager_holdings",include_changes=False,top_n=10,**p["query"]))
    if op == "north":
        from src.tools.northbound_tool import NorthboundFlowTool
        from zoneinfo import ZoneInfo
        result=json.loads(NorthboundFlowTool().execute(lookback_days=p["query"]["days"]))
        if result.get("ok") and result.get("data"):return result
        # HKEX's newer daily reports disclose gross turnover but omit net purchases.
        # Keep the disclosed unit and leave the unavailable net figure null.
        history=[]
        today=datetime.now(ZoneInfo("Asia/Hong_Kong")).date()
        wanted=min(5,p["query"]["days"])
        for back in range(12):
            when=today-timedelta(days=back)
            if when.weekday()>4:continue
            try:
                pack=run({"op":"hkex","query":{"date":when.isoformat()}})
                vals=pack["data"]["northbound_turnover_million_CNY"]
                history.append(dict(trade_date=when.isoformat(),shanghai_turnover=vals["SSE Northbound"],
                                    shenzhen_turnover=vals["SZSE Northbound"],net_buy=None,url=pack["url"]))
            except (KeyError,IndexError,TimeoutError,OSError,ValueError):
                continue
            if len(history)>=wanted:break
        if history:
            return dict(ok=True,source="HKEX",url=history[0]["url"],
                        data=dict(history=history[::-1],unit="CNY million",requested_days=p["query"]["days"],
                                  coverage="Up to five available official trading days; net buying undisclosed."))
        return result
    if op == "south":
        from src.tools.southbound_tool import SouthboundFlowTool
        return json.loads(SouthboundFlowTool().execute(lookback_days=p["query"]["days"]))
    if op == "stockflow":
        from src.tools.fund_flow_tool import FundFlowTool
        return json.loads(FundFlowTool().execute(codes=[p["query"]["code"]],period="daily",days=p["query"]["days"]))
    raise ValueError("Unknown research request")


if __name__=="__main__":
    try:
        result = run(json.load(sys.stdin))
        print(json.dumps({"result":result},allow_nan=False))
    except Exception as exc:
        print(json.dumps({"error":str(exc)[:400] or type(exc).__name__}))

