"""Bind a saved candidate selection to its original market data for local review."""
from . import a1, gs_quant_risk, qlib_portfolio_data


def prepared_book(report):
    bars, sources = qlib_portfolio_data.load_portfolio_data(report["as_of"])
    if gs_quant_risk._fingerprints(sources) != report["source_sha256"]:
        raise ValueError(gs_quant_risk._MISMATCH)
    symbols = sorted(a1.SECTORS)
    data = {s: {b["date"]: b for b in bars[s] if b["date"] <= report["end"]} for s in symbols}
    days = [b["date"] for b in bars["SPY"] if b["date"] <= report["end"]]
    return dict(data=data, symbols=symbols, days=days, decisions=report["factor"]["rankings"])
