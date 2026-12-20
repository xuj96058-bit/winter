"""US SEC bulk mirrors. Filing dates are retained independently of reporting periods."""

from __future__ import annotations

import json
import re

import pyarrow as pa

from .acquire import sec_items
from .equities import check_inputs, scan
from .store import Store

SOURCE = "SEC EDGAR · Syncster public mirror"
SCHEMA = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenue",
    ],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "diluted_eps": ["EarningsPerShareDiluted", "DilutedEarningsLossPerShare"],
    "basic_eps": ["EarningsPerShareBasic", "BasicEarningsLossPerShare"],
    "operating_cash_flow": [
        "NetCashProvidedByUsedInOperatingActivities",
        "CashFlowsFromUsedInOperatingActivities",
    ],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
    ],
    "assets": ["Assets"],
    "equity": ["StockholdersEquity", "EquityAttributableToOwnersOfParent", "Equity"],
    "liabilities": ["Liabilities"],
    "current_assets": ["AssetsCurrent", "CurrentAssets"],
    "current_liabilities": ["LiabilitiesCurrent", "CurrentLiabilities"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"],
    "rd_expense": ["ResearchAndDevelopmentExpense"],
    "inventory": ["InventoryNet", "Inventories"],
    "long_term_debt": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "dividends_paid": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
    "shares_outstanding": ["EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding"],
    "diluted_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
}


def inputs(s, raw, section):
    listing = [i for i in sec_items(raw, download=False) if section in i[1].parts]
    files = check_inputs(s, listing)
    by_table = {}
    for path in files:
        by_table.setdefault(path.parent.name, []).append(path)
    expected = {"financial_statements": (2, 70), "insider_transactions": (4, 83), "form13f": (4, 54)}
    tables, parts = expected[section]
    if len(by_table) != tables or any(len(z) != parts for z in by_table.values()):
        raise ValueError("Incomplete public SEC archive")
    return {k: scan(v) for k, v in by_table.items()}


def issuers(s, install):
    p = install / "config/sec_universe.json"
    s.source(p, "Winter SEC ticker file")
    mapping = {r["symbol"]: (r["cik"], r["name"]) for r in json.loads(p.read_bytes())["members"]}
    # New names in the Dec 2026 capture, checked against 2026 SEC submission rows.
    mapping.update(
        OKTA=("1660134", "Okta"), SN=("1957132", "SharkNinja"), RKT=("1805284", "Rocket Companies")
    )
    cur = install / "data/ndxbots_market"
    key = json.loads((cur / "current.json").read_bytes())["capture"]
    if not re.fullmatch("[0-9TZ]+-[a-f0-9]{8}", key):
        raise ValueError("Bad market capture")
    snap = cur / key / "metadata.json"
    s.source(snap, "Winter research universe")
    meta = json.loads(snap.read_bytes())
    active = set(meta["symbols"])
    rec = [
        dict(
            symbol=sym,
            cik=str(int(cik)).zfill(10),
            issuer=name,
            current_member=sym in active,
            mapping_basis="current issuer lookup only",
        )
        for sym, (cik, name) in mapping.items()
        if cik
    ]
    # Never splice the former Exxon Mobil into the post-reorganisation CIK.
    rec.append(
        dict(
            symbol="XOM-OLD",
            cik="0000034088",
            issuer="Exxon Mobil Corp",
            current_member=False,
            mapping_basis="prior registrant · separate identity",
        )
    )
    if "former_issuers" in s.snapshot["tables"]:
        seen = {r["symbol"] for r in rec}
        used = {r["cik"] for r in rec}
        candidates = s.conn.execute(f"""select symbol,cik,issuer from {s.ref("former_issuers")}
                where status='corroborated' qualify count(*) over(partition by cik)=1 order by symbol""").fetchall()
        for sym, cik, issuer in candidates:
            if sym in seen or cik in used:
                continue
            rec.append(
                dict(
                    symbol=sym,
                    cik=cik,
                    issuer=issuer,
                    current_member=False,
                    mapping_basis="historical candidate · SEC Form 4 and issuer Form 25 near last price",
                )
            )
        s.audit["former_candidates"] = len(candidates)
    s.audit["lookup_missing"] = sorted(active - {v["symbol"] for v in rec})
    s.conn.register("mapping", pa.Table.from_pylist(rec))
    s.conn.execute("create temp table issuers as select * from mapping")
    return len(active)


def financials(root, raw, install):
    with Store(root, "financials") as s:
        c = s.conn
        paths = inputs(s, raw, "financial_statements")
        target = issuers(s, install)
        c.execute(f"""create temp table filings as
          select adsh as accession, lpad(cik,10,'0') as issuer_cik,name as registrant,form,
                 try_strptime(period,'%Y%m%d')::date report_period,fy,fp,
                 strptime(filed,'%Y%m%d')::date filed_at,accepted::timestamp accepted_et
          from {paths["sub"]} where form in ('10-Q','10-K','20-F','40-F','10-Q/A','10-K/A','20-F/A','40-F/A')
          and filed<='20260930'""")
        c.execute("""create temp table selected as select * from filings
            where issuer_cik in (select cik from issuers)""")
        s.add(
            "sec_reports",
            """select f.issuer_cik as cik,f.filed_at as day,
            greatest(f.filed_at, f.accepted_et::date)+1 as available_on,
            f.* exclude(issuer_cik),ends_with(form,'/A') amendment from filings f order by issuer_cik,filed_at""",
            key="cik",
            provider=SOURCE,
            basis="All annual and interim filings in archive · as filed, ET",
        )
        aliases = [
            dict(metric=k, tag=t, priority=i) for k, names in SCHEMA.items() for i, t in enumerate(names)
        ]
        c.register("metric_aliases", pa.Table.from_pylist(aliases))
        c.execute(f"""create temp table values_as_filed as
          select f.issuer_cik as cik,f.accession, f.form,f.registrant,f.fy,f.fp,
                 f.report_period,f.filed_at,f.accepted_et,
                 greatest(f.filed_at,f.accepted_et::date)+1 as available_on,
                 n.tag,n.version,n.uom as unit,try_strptime(n.ddate,'%Y%m%d')::date as day,
                 try_cast(n.qtrs as smallint) as quarters,try_cast(n.value as decimal(38,8)) as amount
          from {paths["num"]} n join selected f on n.adsh=f.accession
          where coalesce(n.coreg,'')='' and coalesce(n.segments,'')='' and n.value is not null
            and n.value<>''""")
        s.audit["ignored_bad_dates_or_values"] = c.execute("""select count(*) from values_as_filed where
               day is null or amount is null or day>filed_at or quarters is null""").fetchall()[0][0]
        s.add(
            "sec_facts",
            """select a.*,i.symbol from values_as_filed a join issuers i using(cik)
              where day is not null and amount is not null and day<=filed_at and quarters is not null
              order by i.symbol,a.day, a.filed_at""",
            provider=SOURCE,
            basis="Unsegmented facts · current CIK lookup · quarterly, YTD and annual durations kept separate",
        )
        # Never choose among conflicting facts. Do not synthesize Q4 from annual results.
        facts = s.ref("sec_facts")
        s.add(
            "sec_metrics",
            f"""with clean as (
           select symbol,cik,accession,form,fy,fp,day,quarters,filed_at,accepted_et,available_on,metric,tag,unit,
             priority,min(amount) as amount from {facts} f join metric_aliases a using(tag)
           where (starts_with(version,'us-gaap/') or starts_with(version,'ifrs-full/') or starts_with(version,'dei/'))
             and unit=case when ends_with(metric,'eps') then 'USD/shares'
                           when metric in ('shares_outstanding','diluted_shares') then 'shares' else 'USD' end
             and quarters in (0,1,2,3,4)
           group by all having min(amount)=max(amount))
           select * exclude(priority) from clean
           qualify row_number() over(partition by symbol,day,quarters,accession,metric,unit order by priority,tag)=1
           order by symbol,day,filed_at""",
            provider=SOURCE,
            basis="Standard tags · no currency conversions · no undocumented quarters or forward fill",
        )
        s.add(
            "sec_coverage",
            f"""with counts as (
            select symbol,count(*) facts,count(distinct accession) reports,min(day) first_period,
                max(day) last_period,max(filed_at) last_filed from {facts} group by symbol)
            select i.*,current_date as day,current_date available_on,coalesce(facts,0) facts,
                   coalesce(reports,0) reports,first_period,last_period,last_filed
            from issuers i left join counts using(symbol) order by i.symbol""",
            provider="Winter IDs + SEC archive",
            basis="Current roster reference · not a historical membership list",
        )
        n, missing = c.execute(f"""select count(*),list(symbol order by symbol) filter(where facts=0)
                   from {s.ref("sec_coverage")} where current_member""").fetchall()[0]
        s.audit.update(target=target, mapped=n, no_facts=missing or [])
        return s.publish()


def insider(root, raw, install):
    with Store(root, "insider") as s:
        c = s.conn
        d = inputs(s, raw, "insider_transactions")
        c.execute(f"""create temp table fmap as select accession_number as accession,document_type as form,
            strptime(filing_date,'%d-%b-%Y')::date as filing_day,try_strptime(period_of_report,'%d-%b-%Y')::date as period_end,
            lpad(issuercik,10,'0') as cik,issuername as issuer,
            upper(coalesce(nullif(trim(issuertradingsymbol),''),'CIK-'||issuercik)) as symbol,
            aff10b5one plan_checkbox from {d["submission"]} where document_type in ('4','4/A')""")
        s.add(
            "form4_owners",
            f"""select f.symbol,f.cik,f.filing_day as day,f.filing_day+1 as available_on,
             f.accession,f.form,o.rptownercik as owner_cik,o.rptownername as owner_name,
             o.rptowner_relationship as relationship,o.rptowner_title as title
             from fmap f join {d["reportingowner"]} o on o.accession_number=f.accession""",
            provider=SOURCE,
            basis="Reporting persons by accession · do not multiply joint filings",
        )
        parts = []
        for derivative, table in [(False, "nonderiv_trans"), (True, "deriv_trans")]:
            parts.append(f"""select accession_number as accession,{table}_sk as entry_id,
                 {str(derivative).lower()} as derivative,
                 try_strptime(trans_date,'%d-%b-%Y')::date as trans_day,
                 trans_code as code,trans_acquired_disp_cd as direction,
                 try_cast(trans_shares as decimal(30,6)) as shares,
                 try_cast(trans_pricepershare as decimal(30,8)) as price,
                 try_cast(shrs_ownd_folwng_trans as decimal(30,6)) as after_shares,
                 direct_indirect_ownership as ownership,security_title as security,
                 trans_pricepershare_fn as price_note,
                 {"undlyng_sec_title" if derivative else "NULL::varchar"} as underlying
                 from {d[table]}""")
        trans = " union all ".join(parts)
        s.add(
            "form4",
            f"""select f.symbol,f.cik,f.issuer,f.filing_day,f.form,f.plan_checkbox,
                t.* exclude(trans_day),t.trans_day as transaction_date,
                t.trans_day as day,f.filing_day+1 as available_on
                from ({trans}) t join fmap f using(accession)
                where t.trans_day between date '1990-01-01' and f.filing_day""",
            provider=SOURCE,
            basis="Form 4 and 4/A as filed · P/S separate from grants, exercises and derivatives",
        )
        s.add(
            "form4_date_review",
            f"""select f.symbol,f.cik,f.filing_day as day,f.filing_day+1 available_on,
                f.form,t.accession,t.entry_id,t.derivative,t.trans_day as invalid_date
                from ({trans}) t join fmap f using(accession)
                where t.trans_day is null or t.trans_day<date '1990-01-01' or t.trans_day>f.filing_day""",
            provider=SOURCE,
            basis="Quarantine · invalid or future transaction dates, never a trade signal",
            require=False,
        )
        s.audit["filings"] = c.execute("select count(*) from fmap").fetchall()[0][0]
        return s.publish()


def institutions(root, raw, install):
    with Store(root, "institutions") as s:
        c = s.conn
        d = inputs(s, raw, "form13f")
        c.execute(f"""create temp table reports as select s.accession_number as accession, lpad(s.cik,10,'0') as cik,
          strptime(s.filing_date,'%d-%b-%Y')::date as filed_at,try_strptime(s.periodofreport,'%d-%b-%Y')::date as period_end,
          s.submissiontype as form,cv.filingmanager_name as manager,cv.amendmenttype as amendment_type,
          cv.isamendment as amendment,cv.reporttype as report_type,sm.isconfidentialomitted as confidential_omitted,
          try_cast(sm.tableentrytotal as bigint) as submitted_lines,
          try_cast(sm.tablevaluetotal as decimal(35,0)) as submitted_value
          from {d["submission"]} s left join {d["coverpage"]} cv using(accession_number)
          left join {d["summarypage"]} sm using(accession_number)
          where s.submissiontype in ('13F-HR','13F-HR/A')""")
        s.add(
            "reports13f",
            """select *,coalesce(period_end,filed_at) as day,filed_at+1 available_on,
              case when filed_at<date '2023-01-03' then 1000 else 1 end as value_unit_usd
              from reports order by cik,period_end,filed_at""",
            key="cik",
            provider=SOURCE,
            basis="13F-HR and HR/A filings · all managers · amendments and confidentiality flags retained",
        )
        s.add(
            "holdings13f",
            f"""select r.cik,r.accession,r.filed_at,r.filed_at+1 as available_on,
              coalesce(r.period_end,r.filed_at) as day,r.form, i.infotable_sk as entry_id,
              i.nameofissuer as issuer,i.titleofclass as share_class, upper(trim(i.cusip)) as cusip,
              try_cast(i.sshprnamt as decimal(26,4)) as shares,i.sshprnamttype as share_unit,i.putcall as option_side,
              i.investmentdiscretion as discretion,i.othermanager as other_manager,
              try_cast(i.value as decimal(30,0)) as reported_value,
              try_cast(i.value as decimal(30,0))*(case when r.filed_at<date '2023-01-03' then 1000 else 1 end) as usd
              from {d["infotable"]} i join reports r on i.accession_number=r.accession""",
            key="cik",
            provider=SOURCE,
            basis="13F rows · pre-2023-01-03 reported in thousands · no option netting or revision summation",
        )
        s.add(
            "checks13f",
            f"""with lines as (select accession,count(*) as n,sum(reported_value) as total,
                count(*) filter(where reported_value is null or shares is null) as missing,
                count(*) filter (where share_unit='SH' and shares>0 and reported_value>0
                       and coalesce(trim(option_side),'')='') as priced,
                avg((reported_value/shares<1)::int) filter (where share_unit='SH' and shares>0
                       and reported_value>0 and coalesce(trim(option_side),'')='') as sub_dollar
                from {s.ref("holdings13f")} group by accession)
             select r.*,n,total,missing,coalesce(n=submitted_lines and total=submitted_value and missing=0,false) as agrees,
               priced,sub_dollar,case when coalesce(priced,0)<10 then 'small_sample'
                    when sub_dollar>0.35 and sub_dollar<0.65 then 'ambiguous'
                    when (value_unit_usd=1 and sub_dollar>=0.65) or
                         (value_unit_usd=1000 and sub_dollar<=0.35) then 'check_unit'
                    else 'consistent' end as scale_check
             from {s.ref("reports13f")} r left join lines using(accession) order by cik,day""",
            key="cik",
            provider=SOURCE,
            basis="Counts and reported totals · price-scale diagnostic following EdgarTools 6.6, never correct by inference",
        )
        s.audit["reports_checked"] = c.execute(
            f"select count(*),count(*) filter (where agrees) from {s.ref('checks13f')}"
        ).fetchall()[0]
        return s.publish()
