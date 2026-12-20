"""Single-security quote availability. Keep price bases separate and show stale observations."""

US_SOURCES = {
    "us_current": ("raw_close", "close", "Yahoo · Winter"),
    "us_sina": ("close", "NULL", "AKShare · Sina US"),
    "us_sip_day": ("raw_close", "aclose", "SIP · historical archive"),
    "us_history": ("close", "aclose", "Liang · composite"),
    "us_tracker": ("Close", "Adj_Close", "Yahoo · Auto-Index"),
}
HK_SOURCES = {
    "hk_daily": ("close", "adj_close", "Yahoo · HK"),
    "ak_daily": ("close", "NULL", "AKShare"),
    "hk_tencent": ("close", "NULL", "Tencent Finance"),
}


def sources(view, tables, symbol, start, end, cutoff):
    if not symbol:
        raise ValueError("Choose one security")
    if symbol.isnumeric():
        raise ValueError("Use a US ticker or a Hong Kong ticker such as 0700.HK")
    choices = HK_SOURCES if symbol.endswith(".HK") else US_SOURCES
    queries = []
    args = []
    for name, (quoted, adjusted, provider) in choices.items():
        if name not in tables:
            continue
        valid = " and valid" if "valid" in tables[name]["fields"] else ""
        label = dict(ak_daily="provider", us_history="'Liang · ' || source").get(name, "'" + provider + "'")
        further = ",received_at desc,provider" if name == "ak_daily" else ""
        queries.append(f"""(select symbol,day,{label} as provider,'day' as kind,
                  {quoted} as quoted_price,{adjusted} as adjusted_close,volume,
                  null::double as bid,null::double as ask,null::varchar as event_utc,
                  '{name}' as dataset
                from {view(name)} where symbol=? and day between ? and ? and available_on<=? {valid}
                 and {quoted}>0 and volume>0 order by day desc{further} limit 1)""")
        args.extend([symbol, start, end, cutoff])
    if choices is US_SOURCES:
        if "alpaca_bars" in tables:
            queries.append(f"""(select symbol,day,'Alpaca · direct SIP','day',close,NULL,volume,
                             NULL,NULL,time_utc,'alpaca_bars' from {view("alpaca_bars")}
                             where symbol=? and day between ? and ? and available_on<=?
                               and interval_name='1d' and volume>0 order by timestamp_ms desc limit 1)""")
            args.extend([symbol, start, end, cutoff])
        if "alpaca_events" in tables:
            queries.append(f"""(select symbol,day,'Alpaca · direct IEX',kind,coalesce(price,close),NULL,
                               volume,bid,ask,time_utc,'alpaca_events' from {view("alpaca_events")}
                            where symbol=? and day between ? and ? and available_on<=? and valid
                            qualify row_number() over(partition by kind order by timestamp_ms desc,time_utc desc,event_id)=1)""")
            args.extend([symbol, start, end, cutoff])
    if not queries:
        raise ValueError("No price sources installed for this market")
    currency = "HKD" if choices is HK_SOURCES else "USD"
    return (
        f"select *,'{currency}' as currency,date_diff('day',day,?) as calendar_days_old from ("
        + " union all ".join(queries)
        + ") order by day desc,event_utc desc nulls last,dataset,kind"
    ), [cutoff, *args]
