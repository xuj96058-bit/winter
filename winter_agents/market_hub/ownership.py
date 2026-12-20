"""Keep filing identity, trading symbol, reporting person and manager separate."""

import re


def lookup_issuer(c, view, tables, symbol, start, end, cutoff, explicit):
    if explicit:
        if not re.fullmatch(r"[0-9]{1,10}", explicit) or not int(explicit) or symbol:
            raise ValueError("Use either issuer_cik or a ticker")
        return explicit.zfill(10)
    if not symbol:
        return None
    if "financial_coverage" in tables:
        ids = c.execute(
            f"""select distinct cik from {view("financial_coverage")}
                      where replace(replace(symbol,'.','-'),'/','-')=? order by 1""",
            [symbol.replace(".", "-")],
        ).fetchall()
        if len(ids) == 1:
            return ids[0][0]
        if ids:
            raise ValueError("Multiple issuers. Choose an issuer CIK.")
    # Outside the company universe a name-only filter may span unrelated issuers.
    ids = c.execute(
        f"""select distinct cik from {view("form4")} where replace(replace(symbol,'.','-'),'/','-')=?
                   and day between ? and ? and available_on<=? limit 2""",
        [symbol.replace(".", "-"), start, end, cutoff],
    ).fetchall()
    if len(ids) > 1:
        raise ValueError("代號曾對應多個申報人，請查 Form 4 代號對照後選擇 CIK。 / Specify issuer_cik.")
    if not ids or ids[0][0] is None:
        raise ValueError("No issuer found for this symbol and period")
    return ids[0][0]


def identities(view, symbol, start, end, cutoff):
    if not symbol:
        raise ValueError("Provide a trading symbol such as SNDK")
    return (
        f"""select symbol,cik,arg_max(issuer,filing_day) as issuer,min(day) first_trade,max(day) as day,
           min(filing_day) as first_filing,max(filing_day) as last_filing,
           count(distinct accession) as filings,count(*) as transactions
           from {view("form4")}
           where replace(replace(symbol,'.','-'),'/','-')=? and day between ? and ? and available_on<=?
           group by symbol,cik order by day desc,cik,symbol""",
        [symbol.replace(".", "-"), start, end, cutoff],
    )


def managers(view, symbol, keyword, start, end, cutoff):
    flt = []
    fields = [start, end, cutoff]
    if symbol:
        if not re.fullmatch(r"[0-9]{1,10}", symbol):
            raise ValueError("Enter a 13F CIK or search using manager")
        flt.append("cik=?")
        fields.append(symbol.zfill(10))
    if keyword:
        flt.append("contains(lower(manager),lower(?))")
        fields.append(keyword)
    additional = (" and " + " and ".join(flt)) if flt else ""
    return (
        f"""select cik,first(manager order by filed_at desc,accession desc) as manager,
           min(day) as first_period,max(day) as day,min(filed_at) first_filing,max(filed_at) last_filing,
           count(distinct accession) filings,count(distinct day) as periods,countif(agrees) as checked
           from {view("checks13f")} where day between ? and ? and available_on<=? {additional}
           group by cik order by last_filing desc,cik""",
        fields,
    )
