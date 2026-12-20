"""Read observed public news versions and extract offline sales/revenue hypotheses."""
from datetime import date, timedelta
import re
from urllib.parse import urlsplit

from . import vibe_news


RULE = "costco_monthly_net_sales_yoy_v1"
QUARTERLY_RULE = "issuer_quarterly_revenue_yoy_v1"
THRESHOLD_PCT = 10.0
MAX_RELEASE_AGE = timedelta(hours=72)
_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_PATTERN = "|".join(_MONTHS)
_RELEASE_PATH = re.compile(
    rf"/news/news-details/(?P<year>[0-9]{{4}})/Costco-Wholesale-Corporation-Reports-"
    rf"(?P<month>{_MONTH_PATTERN})-Sales-Results/default\.aspx/?", re.I)
_ARCHIVE_TITLE = re.compile(rf"Costco (?P<month>{_MONTH_PATTERN}) (?P<year>[0-9]{{4}}) monthly sales", re.I)
_ISSUER_TITLE = re.compile(rf"Costco Wholesale Corporation Reports (?P<month>{_MONTH_PATTERN}) Sales Results", re.I)
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_ARCHIVE_METRIC = re.compile(
    rf"(?:^|[.!?]\s+)net sales (?P<current>{_NUMBER}) billion USD versus "
    rf"(?P<prior>{_NUMBER}) billion USD[,;]\s*growth (?P<change>[+-]?{_NUMBER})%", re.I)
_ISSUER_METRIC = re.compile(
    rf"\breported net sales of \$(?P<current>{_NUMBER}) billion for the retail month of "
    rf"(?P<month>{_MONTH_PATTERN})\b[^.;%]{{0,100}}?,?\s+an? (?P<trend>increase|decrease) "
    rf"of (?P<change>{_NUMBER}) (?:percent|per cent) from \$(?P<prior>{_NUMBER}) billion "
    rf"last year\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:not|never|no|denies|denied|incorrect|estimated?|forecast(?:s|ed)?|"
                        r"expects?|would|could|might|outlook|guidance|projects?|anticipates?|"
                        r"hypothetical|illustrative|unconfirmed|retract\w*)\b", re.I)
_QUARTERS = ("first", "second", "third", "fourth")
_QUARTER = "(first|second|third|fourth)"
_NV_TITLE = re.compile(rf"NVIDIA Announces Financial Results for {_QUARTER} Quarter Fiscal ([0-9]{{4}})", re.I)
_APPLE_TITLE = re.compile(rf"Apple Reports {_QUARTER} Quarter Results", re.I)
_APPLE_PERIOD = re.compile(rf"\bits fiscal ([0-9]{{4}}) {_QUARTER} quarter ended\b", re.I)
_Q_REVENUE = re.compile(
    rf"(?:^|(?:^|(?<=[.!?])\s+)(?P<subject>Apple|NVIDIA|The Company) (?:posted|reported) (?:record )?quarterly )"
    rf"revenue of \$(?P<amount>{_NUMBER}) billion,? (?P<trend>up|down) (?P<change>{_NUMBER})"
    r"(?:%| percent) (?:from (?:a year ago|the year-ago quarter|the same quarter (?:a year ago|last year))|"
    r"year[- ]over[- ]year)\b", re.I)
_WRONG_PERIOD = re.compile(r"\b(?:full[- ]year|annual revenue|annual results|preceding quarter|"
                           r"previous quarter|sequential(?:ly)?|quarter[- ]over[- ]quarter)\b", re.I)


def _classify_change(event, growth, reason):
    event["observed_pct"] = growth
    if vibe_news._stamp(event["available_at"]) - vibe_news._stamp(event["published_at"]) > MAX_RELEASE_AGE:
        return dict(event, reason="stale_when_observed")
    if abs(growth) < THRESHOLD_PCT:
        return dict(event, reason="inside_research_threshold")
    return dict(event, direction="buy" if growth > 0 else "sell", reason=reason)


def _quarterly(row, event):
    link = urlsplit(row["url"])
    if row["origin"] != "public_feed" or link.scheme != "https":
        return event
    if (row["reference"] == "nvidia" and link.hostname == "nvidianews.nvidia.com" and
            link.path.startswith("/news/nvidia-announces-financial-results-")):
        title = _NV_TITLE.fullmatch(row["title"])
        if not title:
            return event
        quarter, year = title.groups()
        symbol = "NVDA"
    elif (row["reference"] == "apple" and link.hostname in {"apple.com", "www.apple.com"} and
          re.fullmatch(r"/newsroom/[0-9]{4}/[0-9]{2}/apple-reports-[a-z]+-quarter-results/?", link.path)):
        title = _APPLE_TITLE.fullmatch(row["title"])
        period = _APPLE_PERIOD.search(row["excerpt"])
        if not title or not period or title[1].lower() != period[2].lower():
            return event
        year, quarter = period.groups()
        symbol = "AAPL"
    else:
        return event
    fiscal_period = f"FY{year}-Q{_QUARTERS.index(quarter.lower()) + 1}"
    event.update(issuer=symbol, symbol=symbol, sector_etf="XLK", rule_id=QUARTERLY_RULE,
                 event_id="EV-" + vibe_news._digest([symbol, "quarterly_revenue_yoy", fiscal_period])[:24],
                 event_type="quarterly_revenue_yoy", period=fiscal_period)
    excerpt = row["excerpt"]
    if _UNCERTAIN.search(excerpt):
        return dict(event, reason="uncertain_or_negated_evidence")
    other_company = any(m["kind"] == "company" and m["symbol"] != symbol for m in row["matches"])
    metric = _Q_REVENUE.search(excerpt)
    if not metric or other_company or _WRONG_PERIOD.search(excerpt[:metric.end()]) or (
            symbol == "NVDA" and re.search(r"\bApple\b", metric[0], re.I)) or (
            symbol == "AAPL" and re.search(r"\bNVIDIA\b", metric[0], re.I)):
        return dict(event, reason="quarterly_revenue_yoy_not_verified")
    amount = float(metric["amount"])
    if amount <= 0:
        return dict(event, reason="quarterly_revenue_yoy_not_verified")
    event["current_revenue_usd_billion"] = amount
    change = float(metric["change"]) * (1 if metric["trend"].lower() == "up" else -1)
    return _classify_change(event, change, "verified_quarterly_revenue_threshold")


def _extract(row, *, managed=True):
    event = _issuer_event(row)
    if managed:
        from .investment_research import enrich_event
        return enrich_event(event, row)
    return event


def _issuer_event(row):
    companies = [m for m in row["matches"] if m["kind"] == "company" and m["basis"] == "title"]
    symbol = companies[0]["symbol"] if len(companies) == 1 else None
    sector = companies[0]["sector_etf"] if len(companies) == 1 else None
    event = dict(event_id="EV-" + vibe_news._digest(["article", row["url"]])[:24],
                 evidence_id=row["id"], source_sha256=row["source_sha256"], title=row["title"],
                 issuer=symbol, symbol=symbol, sector_etf=sector, url=row["url"], publisher=row["publisher"],
                 published_at=row["published_at"], available_at=row["available_at"], excerpt=row["excerpt"],
                 event_type="unclassified", period=None, direction="hold", observed_pct=None,
                 reason="no_qualified_event", rule_id=None, current_sales_usd_billion=None,
                 prior_sales_usd_billion=None, topic=None, model_status="not_requested",
                 topic_origin="none", model=None, analysis_method="evidence_rules")
    link = urlsplit(row["url"])
    path = _RELEASE_PATH.fullmatch(link.path)
    title = _ARCHIVE_TITLE.fullmatch(row["title"]) or _ISSUER_TITLE.fullmatch(row["title"])
    if link.scheme != "https" or link.hostname != "investor.costco.com" or not path or not title:
        return _quarterly(row, event)
    published = vibe_news._stamp(row["published_at"])
    month_name = path["month"].capitalize()
    month = _MONTHS.index(month_name) + 1
    year = published.year - (month > published.month)
    if (title["month"].capitalize() != month_name or int(path["year"]) != published.year or
            (title.groupdict().get("year") and int(title["year"]) != year)):
        return dict(event, reason="ambiguous_release_period")
    period = f"{year:04d}-{month:02d}"
    event.update(event_id="EV-" + vibe_news._digest(["COST", "monthly_net_sales_yoy", period])[:24],
                 issuer="COST", symbol="COST", sector_etf="XLP", event_type="monthly_net_sales_yoy",
                 period=period, rule_id=RULE)
    excerpt = row["excerpt"]
    if _UNCERTAIN.search(excerpt):
        return dict(event, reason="uncertain_or_negated_evidence")
    aggregate = _ARCHIVE_METRIC.search(excerpt)
    # Only use the paraphrase layout in the verified, source-attributed research archive.
    if row["origin"] != "research_archive" or not re.search(rf"\bRetail {month_name}\b", excerpt, re.I):
        aggregate = None
    quoted = _ISSUER_METRIC.search(excerpt)
    metric = aggregate or quoted
    if not metric or (metric is quoted and quoted["month"].capitalize() != month_name):
        return dict(event, reason="monthly_net_sales_not_verified")
    current, prior, growth = (float(metric[key]) for key in ("current", "prior", "change"))
    if metric is quoted and quoted["trend"].lower() == "decrease":
        growth = -growth
    if min(current, prior) <= 0 or abs((current / prior - 1) * 100 - growth) > 0.15:
        return dict(event, reason="reported_growth_disagrees_with_sales")
    event.update(current_sales_usd_billion=current, prior_sales_usd_billion=prior)
    return _classify_change(event, growth, "verified_monthly_net_sales_threshold")


def _annotate(observations, events, known_topics):
    from . import model_tools

    pending = []
    # Empty input returns the adapter's active policy metadata before any model
    # availability check or inference. Its policy version belongs to the adapter.
    policy = model_tools.annotate([])["label_policy"] if known_topics and events else None
    model_fields = ("model_status", "model", "model_reason", "model_sha256", "label_policy", "topic", "topic_origin")
    evidence_fields = ("evidence_id", "source_sha256", "title", "excerpt", "publisher", "url")
    for row, event in zip(observations, events):
        previous = known_topics.get(row["id"]) if known_topics else None
        if (isinstance(previous, dict) and all(previous.get(k) == event[k] for k in evidence_fields)
                and previous.get("model_status") == "completed" and previous.get("model_reason") == "ok"
                and previous.get("model") == model_tools.MODEL_NAME
                and previous.get("model_sha256") == model_tools.MODEL_SHA
                and previous.get("topic_origin") == "rules_replay" and previous.get("label_policy") == policy
                and previous.get("topic") in model_tools.TOPICS):
            event.update({key: previous[key] for key in model_fields})
        else:
            pending.append((row, event))
    for start in range(0, len(pending), model_tools.MAX_ITEMS):
        selected = pending[start:start + model_tools.MAX_ITEMS]
        batch = [row for row, event in selected]
        result = model_tools.annotate(batch)
        status = result.get("status", "failed")
        labels = result.get("labels", [])
        if status == "completed" and (
                [v.get("evidence_id") for v in labels] != [v["id"] for v in batch] or
                any(v.get("topic") not in model_tools.TOPICS for v in labels)):
            status = "invalid_labels"
        for index, (_, event) in enumerate(selected):
            event.update(model_status=status, model=result.get("model"), model_reason=result.get("reason"),
                         model_sha256=result.get("weights_sha256"), label_policy=result.get("label_policy"),
                         topic=labels[index]["topic"] if status == "completed" else None,
                         topic_origin=("provider_replay" if result.get("provider_receipt") else "rules_replay")
                                      if status == "completed" else "none")
            if status == "completed" and result.get("provider_receipt"):
                event["provider_receipt"] = result["provider_receipt"]
        if status != "completed":
            reason = status if status == "invalid_labels" else result.get("reason") or status
            for _, event in pending[start + len(selected):]:
                event.update(model_status="skipped", model_reason=f"skipped_after_{reason}",
                             model=result.get("model"), model_sha256=result.get("weights_sha256"),
                             label_policy=result.get("label_policy"), topic=None, topic_origin="none")
            break


def collect_events(start_date, end_date, *, use_model=False, coverage=None, observed_from=None,
                   observed_until=None, known_topics=None, managed=False):
    """Return distinct public evidence versions in first-observation UTC order.

    The optional exact bounds are inclusive timezone-aware timestamps. All
    comparisons use the version's proven availability time. A content-identical
    reversion cannot create a second trade. Offline model topics are calculated
    from the selected text after filtering and never influence the direction.
    """
    first, last = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if first.isoformat() != start_date or last.isoformat() != end_date or first > last:
        raise ValueError("Expected an inclusive ISO date interval")
    if type(use_model) is not bool:
        raise ValueError("Expected a boolean use_model setting")
    lower = vibe_news._stamp(observed_from) if observed_from is not None else None
    upper = vibe_news._stamp(observed_until) if observed_until is not None else None
    if lower is not None and upper is not None and lower > upper:
        raise ValueError("Reversed observation bounds")
    rows, missing, rejected = vibe_news._sources(*vibe_news._paths(None, None, None))
    if coverage is not None:
        coverage.update(missing_stores=list(missing), rejected=dict(rejected), observations=0)
    stores = {"public_feed", "research_archive", "weekly_source_cache"}
    if stores.issubset(item.partition(":")[0] for item in missing):
        raise ValueError("All public news archives are missing or unreadable")
    known = {}
    for row in rows:
        when = vibe_news._stamp(row["available_at"])
        if when < vibe_news._stamp(row["published_at"]):
            continue
        previous = known.get(row["id"])
        if previous is None or when < previous[0]:
            known[row["id"]] = (when, row)
    observations = [row for when, row in sorted(known.values(), key=lambda pair: (pair[0], pair[1]["id"]))
                    if first <= when.date() <= last and (lower is None or lower <= when)
                    and (upper is None or when <= upper)]
    if coverage is not None:
        coverage["observations"] = len(observations)
    events = [_extract(row, managed=managed) for row in observations]
    if use_model:
        _annotate(observations, events, known_topics)
    return events
