"""Bounded EDGAR adapter for reviewed issuers in the INVESTAT catalog."""
import argparse
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from unicodedata import normalize

from sqlalchemy import text

from app.core.config import PROJECT_ROOT, Settings
from app.source_catalog import execute
from app.web_http import FetchError, Reader

HOST = 'data.sec.gov'
CACHE = PROJECT_ROOT / '.runtime' / 'crawler-sec'
LOCK = 719183401
ARCHIVE_CAP = 100
FORMS = {'4', '4/A', '6-K', '6-K/A', '8-K', '8-K/A', '10-Q', '10-Q/A',
         '10-K', '10-K/A', '20-F', '20-F/A', '40-F', '40-F/A'}
PERIODIC_FORMS = {'10-K', '10-K/A', '10-Q', '10-Q/A', '20-F', '20-F/A', '40-F', '40-F/A'}
MAX_HISTORY_DAYS = 1826
HOLDINGS_FORMS = frozenset({'13F-HR','13F-HR/A','13F-NT','13F-NT/A'})
BENEFICIAL_FORMS = frozenset(f'{name}{amendment}' for name in (
    'SC 13D','SC 13G','SCHEDULE 13D','SCHEDULE 13G') for amendment in ('','/A'))
PERSON_FORMS = BENEFICIAL_FORMS | frozenset({'3','3/A','4','4/A','5','5/A'})
HOST_FAILURES = {'dns_unavailable', 'non_public_dns', 'robots_disallowed', 'robots_html_response',
                 'transport_error', 'finite_request_budget', 'host_clock_requires_review'}


@dataclass(frozen=True)
class Issuer:
    catalog_number: int
    ticker: str | None
    cik: int
    filer_name: str | None = None
    role: Literal['issuer','institution','person'] = 'issuer'
    forms: frozenset[str] = frozenset(FORMS)
    coverage_note: str | None = None
    scheduled: bool = True

    @property
    def url(self):
        return f'https://{HOST}/submissions/CIK{self.cik:010d}.json'


LISTED_ISSUERS = (
    Issuer(1, 'APO', 1858681), Issuer(4, 'JPM', 19617), Issuer(5, 'UBS', 1610520),
    Issuer(13, 'GS', 886982), Issuer(21, 'MS', 895421), Issuer(25, 'BCS', 312069),
    Issuer(33, 'BLK', 2012383), Issuer(34, 'DB', 1159508), Issuer(37, 'C', 831001),
    Issuer(38, 'ASML', 937966), Issuer(47, 'BAC', 70858), Issuer(48, 'KKR', 1404912),
    Issuer(50, 'AB', 825313), Issuer(51, 'BNY', 1390777),
    Issuer(56, 'CBOE', 1374310), Issuer(57, 'META', 1326801), Issuer(58, 'TSM', 1046179),
    Issuer(59, 'NMR', 1163653), Issuer(64, 'SPCX', 1181412),
    Issuer(66, 'NVDA', 1045810), Issuer(67, 'TSLA', 1318605), Issuer(68, 'IBM', 51143),
    Issuer(69, 'LRCX', 707549), Issuer(82, 'CME', 1156375),
)

RELATED_FILERS = (
    Issuer(14,None,938198,'FRIEDLAND ROBERT M','person',PERSON_FORMS,'本人权益申报；不含原目录中的白宫活动视频。'),
    Issuer(26,None,1539747,'DoubleLine Capital LP','institution',frozenset({'40-APP','40-APP/A'}),
           'DoubleLine Capital LP 的公开监管申请及修订。'),
    Issuer(27,None,1777813,'Atreides Management, LP','institution',HOLDINGS_FORMS | BENEFICIAL_FORMS,
           'Gavin Baker 所在机构 Atreides 的申报；不代表本人发言或个人持仓。'),
    Issuer(31,None,1649339,'Scion Asset Management, LLC','institution',HOLDINGS_FORMS,
           'Scion 的历史 13F 申报索引。伯里曾代表机构签署，个人持仓与通讯文章不在此范围。',
           scheduled=False),
    Issuer(35,None,1146184,'CITADEL SECURITIES LLC','institution',frozenset({'X-17A-5','X-17A-5/A'}),
           'Citadel Securities LLC 自身的 FOCUS 申报；与 Citadel Advisors 分列。'),
    Issuer(40,None,1350694,'Bridgewater Associates, LP','institution',HOLDINGS_FORMS,
           '桥水的 13F 季度披露；不代表完整或实时持仓。'),
    Issuer(41,None,1163368,'PACIFIC INVESTMENT MANAGEMENT CO LLC','institution',
           HOLDINGS_FORMS | frozenset({'40-APP','40-APP/A'}),'PIMCO 自有申报；13F-NT 是通知。'),
    Issuer(54,None,1549940,'Allianz Global Investors GmbH','institution',HOLDINGS_FORMS,
           'Allianz Global Investors GmbH 自有 13F 申报；13F-NT 是通知。'),
    Issuer(55,None,1512287,'EASTSPRING INVESTMENTS (SINGAPORE) LTD','institution',HOLDINGS_FORMS,
           '仅 Eastspring 新加坡实体的 13F；13F-NT 是通知。'),
    Issuer(65,None,1423053,'CITADEL ADVISORS LLC','institution',HOLDINGS_FORMS,
           'Citadel Advisors 机构申报；不代表 Ken Griffin 个人持仓或发言。'),
    Issuer(70,None,1715450,'Palihapitiya Chamath','person',PERSON_FORMS,
           'Chamath 本人权益申报；不含 Social Capital 全部持仓或个人发言。'),
    Issuer(83,None,1494730,'Musk Elon','person',PERSON_FORMS,'本人权益申报；不含访谈、社媒或个人投资组合。'),
)
ISSUERS = LISTED_ISSUERS + RELATED_FILERS
SCHEDULED_ISSUERS = tuple(issuer for issuer in ISSUERS if issuer.scheduled)
BY_NUMBER = {issuer.catalog_number:issuer for issuer in ISSUERS}
BY_TICKER = {issuer.ticker: issuer for issuer in LISTED_ISSUERS}
BY_TICKER['BK'] = BY_TICKER['BNY']  # Preserve existing calls using the former NYSE symbol.
BY_CIK = {issuer.cik: issuer for issuer in ISSUERS}


class Endpoint:
    key = 'sec-submissions'
    host = HOST
    allowed = frozenset({f'https://{HOST}/robots.txt', *(issuer.url for issuer in ISSUERS)})

    def url(self, url):
        if url not in self.allowed:
            raise FetchError('url_outside_sec_allowlist')
        return url


def user_agent(settings):
    contact = settings.sec_contact_email.strip()
    if not re.fullmatch(r'[A-Za-z0-9.!#$%&*+/=?^_~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}', contact):
        return None
    return f'PrismQuant academic project {contact}'


def canonical_filer_name(value):
    return re.sub(r'[^a-z0-9]+','',normalize('NFKC',value).casefold())


def form_label(form):
    if form in ('13F-NT','13F-NT/A'):
        return '13F 申报通知'
    if form in ('13F-HR','13F-HR/A'):
        return '13F 季度持仓报告索引'
    return {'X-17A-5':'FOCUS 报告索引','X-17A-5/A':'FOCUS 报告修订索引',
            '40-APP':'SEC 监管申请索引','40-APP/A':'SEC 监管申请修订索引'}.get(form,'申报索引')


def parse(page, issuer):
    """Decode SEC's columnar metadata without guessing dates or issuer identity."""
    try:
        data = json.loads(page.body)
        tickers = data['tickers']
        matches = (isinstance(tickers,list) and issuer.ticker in tickers if issuer.ticker else
                   bool(issuer.filer_name) and
                   canonical_filer_name(data.get('name',''))==canonical_filer_name(issuer.filer_name))
        if int(data['cik']) != issuer.cik or not matches:
            raise FetchError('sec_issuer_mismatch')
        rows = data['filings']['recent']
        columns = tuple(rows[key] for key in (
            'accessionNumber', 'filingDate', 'acceptanceDateTime', 'form', 'primaryDocument'))
        if not all(isinstance(col, list) for col in columns):
            raise ValueError('Invalid columns')
        if len({len(col) for col in columns}) != 1 or len(columns[0]) > 50000:
            raise ValueError('Invalid column lengths')
        records = {}
        for accession, filed, accepted, form, primary in zip(*columns, strict=True):
            if form not in issuer.forms:
                continue
            if not re.fullmatch(r'[0-9]{10}-[0-9]{2}-[0-9]{6}', accession):
                raise ValueError('Invalid accession')
            accepted_at = datetime.fromisoformat(accepted.replace('Z', '+00:00')) if accepted else None
            if accepted_at and accepted_at.utcoffset() is None:
                accepted_at = None
            archive = f'https://www.sec.gov/Archives/edgar/data/{issuer.cik}/{accession.replace("-", "")}'
            # Some ownership records name a transformed XML document. Always
            # give the accession index when the primary path is not a filename.
            filename = (primary if issuer.role=='issuer' and isinstance(primary,str)
                        and re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,199}', primary)
                        else f'{accession}-index.htm')
            records[accession] = dict(
                cik=issuer.cik, accession=accession, form=form, filed_on=date.fromisoformat(filed),
                accepted_at=accepted_at, primary_url=f'{archive}/{filename}', source_url=issuer.url,
                source_sha256=page.sha256, first_seen_at=page.fetched_at,
            )
        return list(records.values())
    except FetchError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        raise FetchError('sec_payload_invalid') from None


def save(conn, issuer, rows, *, history_days=None):
    """Keep history out of the frontier. Delivery positions follow commit order."""
    conn.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': LOCK})
    coverage_gap = False
    if history_days is not None:
        cutoff = datetime.now(timezone.utc).date() - timedelta(days=history_days)
        newest_regular = conn.execute(text("""SELECT max(filed_on) FROM crawler_sec_filings
            WHERE cik=:cik AND collection_kind='regular'"""), {'cik':issuer.cik}).scalar_one()
        if newest_regular is None:
            return {'status':'history_needs_baseline','saved':0}
        selected = [row for row in rows if row['form'] in PERIODIC_FORMS
                    and cutoff <= row['filed_on'] < newest_regular][:60]
    elif not issuer.scheduled:
        previous = set(conn.execute(text(
            'SELECT accession FROM crawler_sec_filings WHERE cik=:cik'), {'cik': issuer.cik}).scalars())
        selected = [row for row in rows[:ARCHIVE_CAP] if row['accession'] not in previous]
    else:
        previous = set(conn.execute(text(
            "SELECT accession FROM crawler_sec_filings WHERE cik=:cik AND collection_kind='regular' "
            "ORDER BY position DESC LIMIT 100"), {'cik': issuer.cik}).scalars())
        frontier = next((index for index, row in enumerate(rows) if row['accession'] in previous), None)
        coverage_gap = bool(previous and rows and frontier is None)
        selected = rows[:frontier] if frontier is not None else rows if previous else rows[:25]
    inserted = []
    kind = 'history' if history_days is not None or not issuer.scheduled else 'regular'
    for row in reversed(selected):
        position = conn.execute(text("""
            INSERT INTO crawler_sec_filings
              (cik, accession, filed_on, accepted_at, form, primary_url, source_url, source_sha256, first_seen_at,collection_kind)
            VALUES (:cik,:accession,:filed_on,:accepted_at,:form,:primary_url,:source_url,:source_sha256,:first_seen_at,:kind)
            ON CONFLICT (cik, accession) DO NOTHING RETURNING position
        """), {**row,'kind':kind}).scalar_one_or_none()
        if position is not None:
            inserted.append(position)
    if history_days is not None:
        return {'status': 'history_saved' if inserted else 'history_no_update', 'saved':len(inserted),
                'periodic_in_window':len(selected), 'history_days':history_days}
    status = 'coverage_gap' if coverage_gap else 'baseline_saved' if inserted and not previous else 'updated' if inserted else 'no_update'
    return {'status': status, 'saved': len(inserted), 'recent_matching': len(rows),
            'bootstrap_cap': 25 if issuer.scheduled else ARCHIVE_CAP,
            'first_cursor': min(inserted, default=None), 'last_cursor': max(inserted, default=None)}


def record_status(conn, issuer, checked_at, result):
    conn.execute(text("""
        INSERT INTO crawler_sec_runs (cik,checked_at,status,detail)
        VALUES (:cik,:checked,:status,CAST(:detail AS jsonb))
        ON CONFLICT (cik) DO UPDATE SET checked_at=excluded.checked_at,
            status=excluded.status,detail=excluded.detail
        WHERE crawler_sec_runs.checked_at <= excluded.checked_at
    """), {'cik': issuer.cik, 'checked': checked_at, 'status': result['status'], 'detail': json.dumps(result)})


def in_backoff(conn):
    return bool(conn.execute(text("""
        SELECT blocked_until>clock_timestamp() FROM crawler_sec_schedule WHERE singleton
    """)).scalar_one())


def record_backoff(conn, delay):
    conn.execute(text("""
        UPDATE crawler_sec_schedule
        SET blocked_until=GREATEST(blocked_until,clock_timestamp()+make_interval(secs=>:delay))
        WHERE singleton
    """), {'delay': delay})


def collect(settings, issuers, *, reader_factory=Reader, checkpoint=None, persist=True,
            mode='manual', history_days=None):
    agent = user_agent(settings)
    if agent is None:
        return {'source': 'sec', 'status': 'contact_required', 'items': []}
    if execute(settings, in_backoff, readonly=True):
        return {'source': 'sec', 'status': 'backoff', 'items': []}
    items = []
    batch_started = datetime.now(timezone.utc)
    stop_issue = None

    def finish(status):
        reason, http = stop_issue if stop_issue else (None,None)
        report = {'source':'sec','mode':mode,'status':status,'items':items}
        if reason:
            report.update(reason=reason,http_status=http)
        if persist:
            def store_round(conn):
                conn.execute(text("""INSERT INTO crawler_sec_rounds
                  (started_at,mode,status,reason,http_status,intended,checked,saved)
                  VALUES (:at,:mode,:status,:reason,:http,:intended,:checked,:saved)"""),
                  {'at':batch_started,'mode':mode,'status':status,'reason':reason,'http':http,
                   'intended':len(issuers),'checked':len(items),'saved':sum(x.get('saved',0) for x in items)})
                conn.execute(text("DELETE FROM crawler_sec_rounds WHERE started_at < clock_timestamp()-interval '14 days'"))
            execute(settings, store_round)
        return report
    try:
        with reader_factory(Endpoint(), cache_dir=CACHE, user_agent=agent, content_types=('application/json',),
                            max_requests=len(issuers)+2, max_seconds=110, request_timeout=8,
                            max_bytes=8*1024*1024,checkpoint=checkpoint) as reader:
            for issuer in issuers:
                started = datetime.now(timezone.utc)
                try:
                    page = reader.fetch(issuer.url)
                    rows = parse(page, issuer)
                    if persist:
                        def store(conn):
                            result = save(conn, issuer, rows, history_days=history_days)
                            if history_days is None:
                                record_status(conn, issuer, started, result)
                            return result
                        result = execute(settings, store)
                    else:
                        result = {'status': 'parsed', 'matching': len(rows), 'forms': sorted({r['form'] for r in rows})}
                except FetchError as error:
                    result = {'status': 'unavailable', 'reason': str(error), 'http_status': error.http_status,
                              'retry_seconds': error.retry_seconds}
                    if (persist and history_days is None and str(error) not in HOST_FAILURES
                            and error.http_status not in (401,403,429,503)):
                        execute(settings, record_status, issuer, started, result)
                    if error.http_status in (401, 403, 429, 503):
                        delay = max(error.retry_seconds or 0, 3600 if error.http_status in (401, 403) else 900)
                        execute(settings, record_backoff, delay)
                items.append({'ticker':issuer.ticker,'catalog_number':issuer.catalog_number,**result})
                # A host-level refusal applies to the rest of the batch.
                if result.get('http_status') in (401, 403, 429, 503) or result.get('reason') in HOST_FAILURES:
                    stop_issue = (result['reason'],result.get('http_status'))
                    break
    except FetchError as error:
        stop_issue = (str(error),error.http_status)
    if stop_issue and not any(x['status'] != 'unavailable' for x in items):
        return finish('busy' if stop_issue[0]=='source_busy' else 'unavailable')
    return finish('completed' if len(items) == len(issuers) and
                  all(item['status'] not in ('unavailable','history_needs_baseline') for item in items) else 'partial')


def scheduled(settings, checkpoint=None):
    if not settings.sec_discovery_enabled:
        return {'source': 'sec', 'status': 'disabled'}
    if not user_agent(settings):
        return {'source': 'sec', 'status': 'contact_required'}

    def reserve(conn):
        return conn.execute(text("""
            UPDATE crawler_sec_schedule SET next_at=clock_timestamp()+interval '15 minutes'
            WHERE singleton AND next_at<=clock_timestamp() RETURNING singleton
        """)).scalar_one_or_none()

    if not execute(settings, reserve):
        return {'source': 'sec', 'status': 'not_due'}
    return collect(settings, SCHEDULED_ISSUERS, checkpoint=checkpoint, mode='scheduled')


def main():
    parser = argparse.ArgumentParser(description='Collect approved EDGAR filing metadata without a model.')
    parser.add_argument('--ticker', choices=BY_TICKER, action='append')
    parser.add_argument('--source-number',type=int, choices=BY_NUMBER, action='append',
                        help='Reviewed catalog source number, including institutions and reporting persons.')
    parser.add_argument('--dry-run', action='store_true', help='Fetch and validate without saving filings.')
    parser.add_argument('--history-days', type=int, help='Backfill annual and quarterly reports from SEC recent submissions.')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error('Choose a new output path')
    if args.history_days is not None and (not (args.ticker or args.source_number) or
                                         not 1 <= args.history_days <= MAX_HISTORY_DAYS):
        parser.error(f'For history, specify issuers and a window from 1 to {MAX_HISTORY_DAYS} days.')
    specified = [BY_TICKER[key] for key in args.ticker or ()] + [BY_NUMBER[n] for n in args.source_number or ()]
    issuers = tuple(dict.fromkeys(specified)) if specified else SCHEDULED_ISSUERS
    if args.history_days is not None and any(x.role!='issuer' for x in issuers):
        parser.error('Annual and quarterly report backfill is only available for listed issuers.')
    report = collect(Settings(), issuers, persist=not args.dry_run, history_days=args.history_days,
                     mode='history' if args.history_days is not None else 'manual')
    result = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        with args.out.open('x', encoding='utf8') as stream:
            stream.write(result)
    print(result)
    return 0 if report['status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
