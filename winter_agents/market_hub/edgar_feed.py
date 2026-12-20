"""Offline EdgarTools references and optional explicit, contact-identified SEC reads."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import date, timedelta
from decimal import Decimal
from importlib.metadata import version

import requests
from defusedxml.ElementTree import fromstring

from .store import Store, json_text
from .updates import merge


def setup(root):
    os.environ["EDGAR_LOCAL_DATA_DIR"] = str(root / "edgar_cache")


def reference(root, raw=None, install=None):
    setup(root)
    from edgar.reference.tickers import cusip_ticker_mapping

    with Store(root, "edgartools") as s:
        mapping = cusip_ticker_mapping(allow_duplicate_cusips=True).reset_index()
        s.conn.register("xref", mapping)
        s.audit.update(version=version("edgartools"), input_rows=len(mapping))
        s.add(
            "cusip_reference",
            """with names as (select distinct upper(trim(Cusip)) as cusip,
            upper(trim(Ticker)) as symbol from xref where length(trim(Cusip))=9 and length(trim(Ticker))>0)
            select current_date as day,current_date as available_on,cusip,symbol,
            count(*) over(partition by cusip) as alternatives from names order by symbol,cusip""",
            provider="EdgarTools " + version("edgartools"),
            basis="Offline package reference · retrospective · ambiguous CUSIPs retained",
        )
        return s.publish()


def valid_contact():
    x = os.getenv("SEC_USER_AGENT", "").strip()
    return bool(
        x.isascii()
        and x.isprintable()
        and len(x) <= 240
        and re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", x)
    )


def _read(s, url, limit=60_000_000):
    if not valid_contact() or os.environ.get("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("SEC contact not configured or network disabled")
    if not re.fullmatch(
        r"https://(?:data\.sec\.gov/(?:api/xbrl/companyfacts|submissions)/CIK\d{10}\.json|"
        r"www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[a-zA-Z0-9._-]+\.(?:xml|json))",
        url,
    ):
        raise ValueError("Unsupported SEC URL")
    time.sleep(0.6)
    with requests.Session() as http:
        http.trust_env = False
        with http.get(
            url,
            headers={"User-Agent": os.environ["SEC_USER_AGENT"].strip()},
            timeout=(10, 45),
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise ValueError("SEC unavailable")
            data = bytearray()
            for block in response.iter_content(262144):
                if len(data) + len(block) > limit:
                    raise ValueError("SEC file exceeds configured limit")
                data.extend(block)
    s.inputs.append(
        dict(
            file=url.rsplit("/", 1)[-1],
            source=url,
            bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )
    )
    return bytes(data)


def _amount(x):
    if x is None or str(x).strip().lower() in ("", "nan", "nat", "none"):
        return None
    v = Decimal(str(x))
    if not v.is_finite():
        raise ValueError("Invalid value")
    return str(v)


def parse4(xml, meta):
    """Use the EdgarTools table parsers without additional owner lookups or network calls."""
    from edgar.ownership.forms import child_text, find_element, parse_document
    from edgar.ownership.table_containers import DerivativeTable, NonDerivativeTable

    tree = fromstring(xml, forbid_dtd=True)
    if tree.tag.rsplit("}", 1)[-1] != "ownershipDocument":
        raise ValueError("Expected a Form 4")
    root = parse_document(xml.decode("utf-8-sig"))
    issuer = find_element(root, "issuer")
    if (
        issuer is None
        or not child_text(issuer, "issuerCik")
        or child_text(issuer, "issuerCik").zfill(10) != meta["cik"]
    ):
        raise ValueError("Not the requested issuer")
    rows = []
    for tag, cls, deriv in [
        ("nonDerivative", NonDerivativeTable, False),
        ("derivative", DerivativeTable, True),
    ]:
        table = find_element(root, tag + "Table")
        if table is None:
            continue
        data = cls.extract_transactions(table).data
        items = [] if data is None else data.to_dict("records")
        if len(items) != sum(
            1 for node in tree.iter() if node.tag.rsplit("}", 1)[-1] == tag + "Transaction"
        ):
            raise ValueError("Incomplete Form 4 parse")
        for r in items:
            day = date.fromisoformat(str(r["Date"])[:10])
            if not date(1990, 1, 1) <= day <= meta["filed_at"]:
                raise ValueError("Invalid Form 4 date")
            rows.append(
                dict(
                    **meta,
                    day=day,
                    symbol=child_text(issuer, "issuerTradingSymbol") or "CIK-" + meta["cik"],
                    entry_id=len(rows),
                    derivative=deriv,
                    code=r.get("Code"),
                    direction=r.get("AcquiredDisposed"),
                    security=r.get("Security"),
                    shares=_amount(r.get("Shares")),
                    price=_amount(r.get("Price")),
                    after_shares=_amount(r.get("Remaining")),
                )
            )
    return rows


def parse13(xml, meta):
    from edgar.thirteenf.parsers.infotable_xml import parse_infotable_xml

    tree = fromstring(xml, forbid_dtd=True)
    if tree.tag.rsplit("}", 1)[-1] != "informationTable":
        return []
    count = sum(1 for node in tree.iter() if node.tag.rsplit("}", 1)[-1] == "infoTable")
    frame = parse_infotable_xml(xml.decode("utf-8-sig"))
    if count != len(frame):
        raise ValueError("Incomplete 13F parse")
    day = meta["period_end"]
    if day > meta["filed_at"]:
        raise ValueError("Invalid report period")
    return [
        dict(
            **meta,
            day=day,
            entry_id=i,
            cusip=r["Cusip"],
            share_class=r["Class"],
            issuer=r["Issuer"],
            option_side=r["PutCall"],
            reported_value=int(r["Value"]),
            shares=int(r["SharesPrnAmount"]),
            share_unit=r["Type"],
        )
        for i, r in enumerate(frame.to_dict("records"))
    ]


def company_rows(obj, cik, received):
    if str(obj["cik"]).zfill(10) != cik:
        raise ValueError("Wrong company")
    out = []
    for tax, tags in obj["facts"].items():
        for tag, record in tags.items():
            for unit, points in record["units"].items():
                for r in points:
                    day = date.fromisoformat(r["end"])
                    filed = date.fromisoformat(r["filed"])
                    start = date.fromisoformat(r["start"]) if r.get("start") else None
                    if not (day <= filed <= date.today()) or (start and start > day):
                        continue
                    item = dict(
                        cik=cik,
                        accession=r["accn"],
                        day=day,
                        period_start=start,
                        filed_at=filed,
                        available_on=filed + timedelta(days=1),
                        taxonomy=tax,
                        tag=tag,
                        unit=unit,
                        form=r["form"],
                        amount=_amount(r["val"]),
                        fy=r.get("fy"),
                        fp=r.get("fp"),
                    )
                    item["fact_id"] = hashlib.sha256(json_text(item).encode()).hexdigest()
                    out.append(dict(item, received_at=received))
    return out


def _latest(s, cik, kind):
    obj = json.loads(_read(s, "https://data.sec.gov/submissions/CIK" + cik + ".json"))
    if str(obj["cik"]).zfill(10) != cik:
        raise ValueError("Incorrect CIK")
    data = obj["filings"]["recent"]
    forms = {"4", "4/A"} if kind == "form4" else {"13F-HR", "13F-HR/A"}
    n = next((i for i, form in enumerate(data["form"]) if form in forms), None)
    if n is None:
        raise ValueError("No recent filing")
    accession = data["accessionNumber"][n]
    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        raise ValueError("Invalid accession")
    day = date.fromisoformat(data["filingDate"][n])
    accepted = date.fromisoformat(data["acceptanceDateTime"][n][:10])
    meta = dict(
        cik=cik,
        accession=accession,
        filed_at=day,
        available_on=max(day, accepted) + timedelta(days=1),
        accepted_utc=data["acceptanceDateTime"][n],
        form=data["form"][n],
        received_at=s.created,
    )
    folder = (
        "https://www.sec.gov/Archives/edgar/data/" + str(int(cik)) + "/" + accession.replace("-", "") + "/"
    )
    if kind == "form4":
        doc = data["primaryDocument"][n].split("/")[-1]
        return parse4(_read(s, folder + doc), meta)
    meta["period_end"] = date.fromisoformat(data["reportDate"][n])
    docs = json.loads(_read(s, folder + "index.json", 2_000_000))["directory"]["item"]
    names = [
        d["name"]
        for d in docs
        if d["name"].lower().endswith(".xml") and d["name"] != data["primaryDocument"][n].split("/")[-1]
    ]
    if len(names) > 6:
        raise ValueError("Unexpected attachment count")
    result = []
    for name in names:
        rows = parse13(_read(s, folder + name), meta)
        for item in rows:
            item["entry_id"] = len(result)
            result.append(item)
    return result


def ingest(root, cik, kind):
    if not valid_contact():
        raise ValueError("SEC contact not configured")
    if not re.fullmatch(r"\d{1,10}", cik) or not int(cik) or kind not in ("companyfacts", "form4", "13f"):
        raise ValueError("Enter a CIK and choose Company Facts, Form 4 or 13F")
    setup(root)
    cik = cik.zfill(10)
    name = "edgar_" + kind
    with Store(root, name) as s:
        try:
            if kind == "companyfacts":
                obj = json.loads(
                    _read(s, "https://data.sec.gov/api/xbrl/companyfacts/CIK" + cik + ".json"),
                    parse_float=Decimal,
                )
                rows = company_rows(obj, cik, s.created)
            else:
                rows = _latest(s, cik, kind)
        except Exception:
            raise ValueError("SEC request or parse failed. Previous data retained.") from None
        if not rows:
            raise ValueError("No new SEC records")
        fields = "fact_id" if kind == "companyfacts" else "cik,accession,entry_id"
        merge(
            s,
            name,
            rows,
            fields,
            "SEC · EdgarTools " + version("edgartools"),
            "Direct · individual filings and revisions · values as reported · no automatic merge",
            key="cik",
        )
        s.audit.update(prior=s.baseline, cik=cik, kind=kind, rows=len(rows))
        return dict(table=name, rows=len(rows), version=s.publish())
