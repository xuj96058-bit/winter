"""Read an explicit issuer guidance revision from a single verbatim passage."""
import re


_NUMBER = r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_CURRENCY = r"US\$|HK\$|USD|HKD|RMB|CNY|EUR|GBP|\$|€|£|¥|￥"
_SCALE = r"trillion|billion|million|thousand|兆|萬億|万亿|億|亿|萬|万"
_MEASURE = (r"percentage\s+points?|basis\s+points?|percent(?:age)?|per\s+cent|bps|%"
            r"|個百分點|个百分点|百分點|百分点|基點|基点|美元|港元|港幣|港币|人民幣|人民币|歐元|欧元|元")
_ATOM = rf"(?:(?:{_CURRENCY})\s*)?{_NUMBER}(?:\s*(?:{_SCALE}))?(?:\s*(?:{_MEASURE}))?"
_DASH = r"\s*(?:[-–—~～]|至)\s*"
_VALUE = rf"{_ATOM}(?:{_DASH}{_ATOM})?"
_ATOM_PARTS = re.compile(rf"(?P<currency>{_CURRENCY})?\s*{_NUMBER}(?:\s*(?P<scale>{_SCALE}))?"
                         rf"(?:\s*(?P<measure>{_MEASURE}))?", re.I)
_VALUE_PARTS = re.compile(rf"(?P<first>{_ATOM})(?:{_DASH}(?P<last>{_ATOM}))?", re.I)
_PERIOD = re.compile(r"\b(?:FY\s*20\d{2}(?:\s*Q[1-4])?|Q[1-4](?:\s+(?:FY\s*)?20\d{2})?|"
                     r"fiscal(?:\s+year)?\s+20\d{2})\b|20\d{2}\s*(?:財年|财年|年度)(?:第[一二三四1-4]季)?", re.I)
_REVISION = r"(?:rais(?:ed|es)|lower(?:ed|s)|revis(?:ed|es)|cut[s]?|increas(?:ed|es)|reduc(?:ed|es)|lift(?:ed|s))"
_GUIDANCE = r"(?:guidance|outlook|forecast)(?:\s+range)?"
_OLD_NEW = rf"(?P<old>{_VALUE})\s+to\s+(?P<new>{_VALUE})"
_ENGLISH = re.compile(rf"(?:\b{_REVISION}\b[\w\s’'%-]{{0,85}}?\b{_GUIDANCE}\b|"
                      rf"\b{_GUIDANCE}\b\s+(?:(?:was|is|has\s+been)\s+)?{_REVISION})"
                      rf"\s+from\s+{_OLD_NEW}", re.I)
_ZH_ACTION = r"上調|上调|下調|下调|調降|调降|調升|调升|調低|调低|調高|调高|修訂|修订|修正|調整|调整"
_CHINESE = re.compile(rf"(?P<guide>指引|財測|财测|盈利預測|盈利预测|營收展望|营收展望)"
                      rf"(?:範圍|范围)?[\s，,]*(?:從|从|由)\s*(?P<old>{_VALUE})\s*(?P<action>{_ZH_ACTION})?"
                      rf"(?:至|到|為|为)\s*(?P<new>{_VALUE})", re.I)
_EXCLUDE = re.compile(r"\b(?:analysts?|consensus|brokerage|price\s+target|target\s+price|actuals?|"
                      r"not|never|might|could|would|may\s+(?:raise|cut|revise)|plans?\s+to|expects?\s+to)\b"
                      r"|分析[師师]|券商|目[標标][價价]|市場預期|市场预期|或將|或将|可能|擬將|拟将|並未|并未|未有|未曾"
                      rf"|(?:未|不)(?:會|会)?(?:{_ZH_ACTION})", re.I)
_CONTEXT = re.compile(r"^(?:[,，:：()（）”’\x22']|(?:as|after|because|due|on|following|amid|reflecting|in|"
                      r"for|while|and|with|before|based|effective|according)\b|因|以反映|並|并)", re.I)


def _unit(value):
    ends = _VALUE_PARTS.fullmatch(value)
    pieces = [_ATOM_PARTS.fullmatch(token).groupdict() for token in ends.groups() if token]
    # For a range such as "$10–11 billion", the outside markers apply to both
    # endpoints. Never borrow a missing unit from the other guidance version.
    units = {}
    for part in ("currency", "scale", "measure"):
        values = {re.sub(r"\s+", " ", row[part]).lower() for row in pieces if row[part]}
        if len(values) > 1:
            return None
        units[part] = next(iter(values), "")
    currency, scale, measure = (units[key] for key in ("currency", "scale", "measure"))
    if not (currency or measure) or (currency and measure):
        return None
    if currency:
        return " ".join(token for token in (currency.upper(), scale) if token)
    if scale and (measure in ("%", "bps") or "percent" in measure):
        return None
    if measure in ("%", "percent", "percentage", "per cent"):
        return "%"
    if measure in ("percentage point", "percentage points"):
        return "percentage points"
    if measure in ("basis point", "basis points", "bps"):
        return "basis points"
    return scale + measure


def guidance_change(quote):
    """Return literal old/new values only for one unambiguous, unit-matched revision."""
    if not isinstance(quote, str) or not quote or len(quote) > 10_000:
        return None
    found = []
    for clause in re.split(r"[;；。!?！？\n]|\.(?=\s|$)", quote):
        if _EXCLUDE.search(clause):
            continue
        for pattern in (_ENGLISH, _CHINESE):
            for match in pattern.finditer(clause):
                if pattern is _CHINESE and not match["action"] and not re.search(_ZH_ACTION, clause[:match.start()][-45:]):
                    continue
                tail = clause[match.end():].lstrip()
                if tail and not _CONTEXT.match(tail):
                    continue
                old, new = match["old"].strip(), match["new"].strip()
                unit = _unit(old)
                if not unit or unit != _unit(new):
                    continue
                periods = {p[0] for p in _PERIOD.finditer(clause)}
                if len(periods) > 1:
                    continue
                result = dict(previous=old, new=new, unit=unit)
                if periods:
                    result["period"] = periods.pop()
                found.append(result)
    return found[0] if len(found) == 1 else None
