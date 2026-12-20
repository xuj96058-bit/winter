"""SEC Company Facts and EDGAR submission history. Never splice different registrants."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime

import pyarrow as pa

from .acquire import facts_items
from .equities import check_inputs, scan
from .sec_archive import SOURCE, issuers
from .store import Store


def existing(root, raw, install):
    ledger = install / "data/evidence_data/ledger.sqlite3"
    if not ledger.is_file():
        raise ValueError("No existing evidence ledger")
    with Store(root, "existing") as s:
        db = sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            db.execute("pragma query_only=1")
            raw_rows = db.execute(
                "select digest,received,payload from evidence where kind='financial' order by seq"
            ).fetchall()
        finally:
            db.close()
        rows = []
        for fp, received, text in raw_rows:
            doc = json.loads(text)
            pub = doc["published_at"]
            if not all(datetime.fromisoformat(v).tzinfo for v in (received, pub)):
                raise ValueError("Missing financial timestamp")
            rows.append(
                dict(
                    symbol=doc["security_id"].removeprefix("US."),
                    security_id=doc["security_id"],
                    metric=doc["metric"],
                    amount=float(doc["value"]),
                    unit=doc["unit"],
                    accession=doc["accession"],
                    day=date.fromisoformat(doc["period_end"]),
                    period_start=doc.get("period_start"),
                    published_at=pub,
                    received_at=received,
                    available_on=max(datetime.fromisoformat(t).date() for t in (pub, received)),
                    provider=doc["source"],
                    url=doc["url"],
                    ledger_digest=fp,
                )
            )
        if not rows:
            raise ValueError("Empty ledger")
        s.conn.register("ledger", pa.Table.from_pylist(rows))
        s.add(
            "winter_financials",
            "select * from ledger",
            provider="Winter · SEC / PtData / issuer IR",
            basis="Original time and receipt · source preserved per row",
        )
        prior = s.snapshot["tables"].get("winter_financials", {})
        if prior.get("sha256") == s.pending["winter_financials"]["sha256"]:
            return prior["version"]
        return s.publish()


def company(root, raw, install):
    with Store(root, "companyfacts") as s:
        c = s.conn
        n = issuers(s, install)
        files = check_inputs(s, facts_items(raw, False))
        statements = scan([p for p in files if p.parent.name == "facts"])
        submissions = scan([p for p in files if p.parent.name == "filings"])
        # SEC acceptance timestamps may differ from official filing dates; keep both.
        s.add(
            "sec_index",
            f"""select cik,accessionNumber as accession,form,filingDate::date as day,
               try_cast(reportDate as date) as report_date,acceptanceDateTime as accepted_utc,
               greatest(filingDate::date,try_cast(substr(acceptanceDateTime,1,10) as date))+1 as available_on,
               primaryDocument as primary_document,items
               from {submissions}
               where try_cast(filingDate as date) between date '2005-01-01' and current_date
                 and (cik in (select cik from issuers) or
                   (form in ('4','4/A','13F-HR','13F-HR/A') and filingDate>='2006-01-01'))""",
            key="cik",
            provider=SOURCE,
            basis="EDGAR submissions · raw acceptance time · issuer and reporting person entries may share an accession",
        )
        c.execute(f"""create temp table doc_index as select cik,accession,max(accepted_utc) as accepted_utc,
                 max(available_on) as available_on from {s.ref("sec_index")} where cik in (select cik from issuers)
                 group by 1,2""")
        # Archive all units, exact dates and revisions. Do not assume USD or a calendar fiscal year.
        s.add(
            "companyfacts",
            f"""with x as (
             select lpad(cik,10,'0') as issuer,entity_name,taxonomy,tag,label,unit,try_cast("start" as date) period_start,
               try_cast("end" as date) as day,try_cast(val as decimal(38,10)) as amount,
               accn as accession,fy,fp,form,try_cast(filed as date) as filed_at,frame
             from {statements} where lpad(cik,10,'0') in (select cik from issuers))
             select i.symbol,i.cik,x.* exclude(issuer),f.accepted_utc,
                 greatest(x.filed_at+1,f.available_on) as available_on
             from x join issuers i on x.issuer=i.cik left join doc_index f
                  on x.issuer=f.cik and f.accession=x.accession
             where x.amount is not null and x.day between date '1980-01-01' and x.filed_at
                   and x.filed_at<=current_date and (x.period_start is null or x.period_start<=x.day)
             order by i.symbol,x.day,x.filed_at""",
            provider=SOURCE,
            basis="Exact XBRL dates, original units, all versions · filing+1 day or later for daily screens",
        )
        s.add(
            "financial_coverage",
            f"""with stats as (
             select symbol,count(*) company_facts,count(distinct accession) filings,min(filed_at) first_filing,
               max(filed_at) last_filing,max(day) latest_period,count(accepted_utc) with_time from {s.ref("companyfacts")} group by 1),
             tags as (select symbol,count(distinct metric) metrics,count(*) numbers from {s.ref("sec_metrics")} group by 1),
             ledger as (select symbol,count(*) as local_records from {s.ref("winter_financials")} group by 1)
             select c.symbol,c.issuer,c.cik,c.current_member,c.mapping_basis,current_date as day,current_date as available_on,
                 c.facts as statement_facts,coalesce(stats.company_facts,0) company_facts,
                 coalesce(tags.metrics,0) metrics,coalesce(ledger.local_records,0) local_records,
                 coalesce(stats.filings,0) filings,stats.first_filing,stats.last_filing,stats.latest_period,stats.with_time
             from {s.ref("sec_coverage")} c left join stats using(symbol) left join tags using(symbol)
                  left join ledger using(symbol) order by c.symbol""",
            provider="Winter + SEC datasets",
            basis="Per mapped security · historical issuers flagged · overlapping sources",
        )
        s.audit["target"] = n
        s.audit["current_counts"] = c.execute(f"""select count(*),count(*) filter(where statement_facts>0),
              count(*) filter(where company_facts>0),count(*) filter(where metrics>0),
              list(symbol) filter(where company_facts=0 and statement_facts=0)
              from {s.ref("financial_coverage")} where current_member""").fetchall()[0]
        return s.publish()
