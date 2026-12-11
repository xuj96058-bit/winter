"""Industry links for comparing a direct stock thesis with a thematic equity fund."""
import re

THEMATIC_PARENTS = {"SMH": "XLK", "IGV": "XLK"}
THEMATIC_NAMES = {
    "SMH": "Semiconductor companies, including chip designers, manufacturers and equipment suppliers",
    "IGV": "North American software and selected interactive media companies",
}
FUND_SOURCES = {
    "SMH": "https://www.vaneck.com/us/en/investments/semiconductor-etf-smh/",
    "IGV": "https://www.ishares.com/us/products/239771/ishares-north-american-techsoftware-etf",
}
STOCK_THEMES = {"NVDA": "SMH", "AMD": "SMH", "MU": "SMH", "AVGO": "SMH",
                "MSFT": "IGV", "ORCL": "IGV", "ADBE": "IGV", "CRM": "IGV"}
_INDUSTRIES = {
    "SMH": r"semiconductors?|chipmakers?|chip manufacturers?|memory chips?|chip designers?",
    "IGV": r"software|enterprise applications?|application subscriptions?",
}


def related_funds(symbol):
    from .investment_research import SECTOR_BY_SYMBOL
    return tuple(etf for etf in (SECTOR_BY_SYMBOL.get(symbol), STOCK_THEMES.get(symbol)) if etf)


def exposure_group(symbol):
    from .investment_research import SECTOR_BY_SYMBOL
    return SECTOR_BY_SYMBOL.get(symbol) or THEMATIC_PARENTS.get(symbol, symbol)


def direct_theme_link(row, symbol):
    from .investment_research import _issuer
    issuer = _issuer(row)
    body = " ".join((row.get("title") or "", row.get("excerpt") or row.get("body") or ""))
    industry = r"\b(?:" + _INDUSTRIES[symbol] + r")\b"
    fact = r"\b(?:revenues?|sales|demand|orders|earnings|shipments?|margins?|profits?|bookings|subscriptions?)\b"
    change = r"\b(?:grew|rose|fell|increased|decreased|declined|expanded|"
    change += r"growth|up|down|reported|recorded)\b"
    for sentence in re.split(r"(?<=[.!?;])\s+", body):
        if not (re.search(fact, sentence, re.I) and re.search(change, sentence, re.I)):
            continue
        if re.search(industry, sentence, re.I):
            return True
        if issuer in {"MU", "NVDA", "AMD", "CRM", "ADBE"} and STOCK_THEMES.get(issuer) == symbol:
            return True
    return False
