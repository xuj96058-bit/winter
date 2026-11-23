"""Read-only exchange of source coverage and collected filing notices."""
from datetime import date, datetime
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.alert_sources import BLOOMBERG_PODCASTS, FEEDS, META_INTERVIEW_TRANSCRIPT
from app import crawler_holdings
from app.crawler_sec import BY_CIK, BY_NUMBER, BY_TICKER, HOLDINGS_FORMS, ISSUERS, SCHEDULED_ISSUERS, form_label, user_agent
from app.crawler_imf import COUNTRIES, INDICATORS, LANDING_URL
from app.crawler_lookup import macro_filters, resolve
from app.crawler_source_reviews import REVIEWED_BLOCKERS, REVIEWED_SOURCE_ENTRIES, review_links
from app.disclosure_browser import BROKERS
from app.repositories.public_records import select_public_records
from app.repositories import crawler_alerts as alerts
from app.source_catalog import execute, load_manifest

router = APIRouter(prefix='/api/v1/crawler', tags=['A2 采集交接'])
CATALOG_FEEDS = {feed.catalog_number: feed for feed in FEEDS.values() if feed.catalog_number is not None}
FEED_COVERAGE = {'macrovoices': 'publisher_episode_links', 'fraunhofer_ipt': 'official_notice_links',
                 'allin_episodes': 'publisher_episode_links', 'a16z_show': 'publisher_episode_links',
                 'bloomberg_odd_lots': 'publisher_episode_links', 'haver_economy': 'publisher_research_links',
                 'gartner_newsroom': 'official_notice_links',
                 'sohu_data_elements': 'publisher_article_links',
                 'meta_collison_interview': 'publisher_interview_links',
                 'zerohedge_rss': 'publisher_article_links',
                 'macro_roundup': 'publisher_article_links',
                 'bcg_podcast': 'publisher_episode_links', 'mckinsey_podcast': 'publisher_episode_links',
                 'rhodium_cim': 'publisher_research_links', 'kuveyt_portfoy': 'official_notice_links',
                 'pxs_research': 'publisher_research_links',
                 **dict.fromkeys(BROKERS, 'issuer_disclosure_links')}
NEW_PUBLISHERS = {
    'meta_collison_interview': ('Meta Newsroom · Patrick Collison 对谈', '只收录 2019 年 11 月 25 日 Meta 发布的三人对谈。INVESTAT 原表未填原始链接，采集范围以此场为准。'),
    'haver_economy': ('Haver Analytics · Economy in Brief', '官网经济评论索引，提供文章标题、日期和链接。Haver 宏观数据库另有客户许可。'),
    'gartner_newsroom': ('Gartner Newsroom', 'Gartner 新闻室公开公告和新闻稿索引。付费研究和图表另有许可。'),
    'bloomberg_odd_lots': ('Bloomberg · Odd Lots', 'Bloomberg 官方节目 Odd Lots 与 Surveillance 的单集索引。'),
    'bloomberg_surveillance': ('Bloomberg · Surveillance', 'Bloomberg 官方节目目录的单集索引。'),
    'allin_episodes': ('All-In Podcast', '官网节目目录的标题、日期和官方播放链接。'),
    'a16z_show': ('The a16z Show', '发布方公开播客订阅的节目标题、日期和单集链接。范围为该节目。'),
    'sohu_data_elements': ('数据要素社 · 搜狐号', '署名为数据要素社的搜狐号文章索引，保留平台发布日期与链接。'),
    'eia_today': ('EIA Today in Energy', '美国能源信息署的官方能源资讯订阅。'),
    'zerohedge_rss': ('ZeroHedge', '公开 RSS 文章索引，仅含标题、订阅时间戳及链接。来源为 ZeroHedge，原始材料或发言另行核对。'),
    'macro_roundup': ('Edward Conard · Macro Roundup', '官方每日订阅列出的文章短标题、期次日期与目录链接。'),
    'bcg_podcast': ('The So What from BCG', 'BCG 官方播客的节目标题、日期及链接。'),
    'mckinsey_podcast': ('The McKinsey Podcast', '麦肯锡授权公开分发的播客节目索引。官网研报采集仍需许可。'),
    'rhodium_cim': ('Rhodium Group · Clean Investment Monitor', '荣鼎参与发布的清洁投资报告索引。ClimateDeck 数据下载仍需登录。'),
    'kuveyt_portfoy': ('Kuveyt Türk Portföy', '基金管理人官网的公告索引。KAP 申报接口仍需开通。'),
}
FEED_ACCESS_MESSAGES = {
    'invalid_robots_type': '订阅托管端没有返回有效的 robots.txt，自动采集待复查。',
    'robots_html_response': '订阅托管端返回网页而非 robots.txt，自动采集待复查。',
}


class Filing(BaseModel):
    position: int
    cik: int
    ticker: str | None
    filer_name: str | None
    filer_role: Literal['issuer','institution','person']
    form_label: str
    catalog_number: int
    accession: str
    filed_on: date
    accepted_at: datetime | None
    form: str
    primary_url: str
    source_url: str
    source_sha256: str
    first_seen_at: datetime
    evidence_kind: Literal['filing_metadata']
    collection_kind: Literal['regular','history']


class FilingPage(BaseModel):
    items: list[Filing]
    next_cursor: int
    has_more: bool


@router.get('/holdings', summary='读取已保存的 SEC 13F 持仓表')
def holdings(request: Request, source_number: Annotated[int, Query(ge=1, le=84)],
             accession: Annotated[str | None, Query(pattern=f'^{crawler_holdings.ACCESSION}$')] = None,
             offset: Annotated[int, Query(ge=0, le=100000)] = 0,
             limit: Annotated[int, Query(ge=1, le=500)] = 100):
    issuer = BY_NUMBER.get(source_number)
    if issuer is None or not issuer.forms.intersection(crawler_holdings.FORMS):
        raise HTTPException(422, detail={'code': 'unsupported_holdings_issuer'})
    if offset and accession is None:
        raise HTTPException(422, detail={'code': 'use_report_accession_for_pagination'})
    page = read(request, crawler_holdings.page, issuer.cik, accession, offset, limit)
    if page is None:
        raise HTTPException(404, detail={'code': 'holdings_snapshot_not_found'})
    return page


def read(request, fn, *args):
    try:
        return execute(request.app.state.settings, fn, *args, readonly=True)
    except SQLAlchemyError:
        raise HTTPException(503, detail={'code': 'crawler_storage_unavailable',
                                         'message': '采集数据暂不可用，请检查数据库和迁移。'}) from None


def select_filings(conn, after, cik, form, limit, window='all', *, recent=False, forms=None, eligible_ciks=None,
                   filed_from=None, filed_to=None):
    order = 'filed_on DESC, accepted_at DESC NULLS LAST, position DESC' if recent else 'position'
    return list(conn.execute(text(f"""
        SELECT position,cik,accession,filed_on,accepted_at,form,primary_url,
               source_url,source_sha256,first_seen_at,collection_kind
        FROM crawler_sec_filings
        WHERE position>:after
          AND (CAST(:cik AS integer) IS NULL OR cik=:cik)
          AND (CAST(:form AS text) IS NULL OR form=:form)
          AND (:window='all' OR collection_kind=:window)
          AND (CAST(:forms AS text[]) IS NULL OR form=ANY(CAST(:forms AS text[])))
          AND (CAST(:eligible_ciks AS integer[]) IS NULL OR cik=ANY(CAST(:eligible_ciks AS integer[])))
          AND (CAST(:filed_from AS date) IS NULL OR filed_on>=:filed_from)
          AND (CAST(:filed_to AS date) IS NULL OR filed_on<=:filed_to)
        ORDER BY {order} LIMIT :limit
    """), {'after':after,'cik':cik,'form':form,'limit':limit,'window':window,
           'forms':forms,'eligible_ciks':eligible_ciks,'filed_from':filed_from,'filed_to':filed_to}).mappings())


@router.get('/filings', response_model=FilingPage)
def filings(request: Request, after: Annotated[int, Query(ge=0, le=2**63-1)] = 0,
            limit: Annotated[int, Query(ge=1, le=100)] = 50,
            ticker: Annotated[str | None, Query(max_length=8)] = None,
            form: Annotated[str | None, Query(max_length=24)] = None,
            window: Literal['all','regular','history'] = 'all',
            source_number: Annotated[int | None, Query(ge=1,le=84)] = None,
            scope: Literal['listed','all'] = 'listed',
            filed_from: date | None = None, filed_to: date | None = None):
    """Fetch listed-issuer notices by default; select another catalog source by number.

    Use scope=all for all tracked roles, and keep filters fixed when resuming a cursor.
    """
    if ticker and source_number is not None:
        raise HTTPException(422, detail={'code':'choose_ticker_or_source_number'})
    if filed_from and filed_to and filed_from > filed_to:
        raise HTTPException(422, detail={'code':'invalid_filing_date_range'})
    issuer = BY_TICKER.get(ticker.upper()) if ticker else BY_NUMBER.get(source_number)
    if (ticker or source_number is not None) and issuer is None:
        raise HTTPException(422, detail={'code': 'unsupported_issuer'})
    eligible = [issuer.cik] if issuer else [x.cik for x in ISSUERS if scope=='all' or x.role=='issuer']
    rows = read(request,lambda c:select_filings(c,after,issuer.cik if issuer else None,
                form.upper() if form else None,limit+1,window,eligible_ciks=eligible,
                filed_from=filed_from,filed_to=filed_to))
    items = []
    for row in rows[:limit]:
        entry=BY_CIK[row['cik']]
        items.append(Filing(**dict(row),ticker=entry.ticker,catalog_number=entry.catalog_number,
                            filer_name=entry.filer_name,filer_role=entry.role,form_label=form_label(row['form']),
                            evidence_kind='filing_metadata'))
    return FilingPage(items=items, next_cursor=items[-1].position if items else after, has_more=len(rows)>limit)


def institutional_texts(conn, source, limit, document_id, *, date_order=False):
    order = "extraction->>'page_date' DESC NULLS LAST," if date_order else ''
    rows = conn.execute(text(f"""
        SELECT document_id,source_key,url,title,first_observed_at,body_sha256,
               extraction->>'page_date' AS page_date,
               extraction->>'published_at' AS published_at,
               extraction->>'date_precision' AS date_precision,
               CASE WHEN CAST(:id AS uuid) IS NOT NULL THEN extraction->>'body_text' END AS main_text
        FROM web_documents
        WHERE source_key IN ('eia','treasury','fed_policy')
          AND (CAST(:source AS text) IS NULL OR source_key=:source)
          AND (CAST(:id AS uuid) IS NULL OR document_id=:id)
        ORDER BY {order} first_observed_at DESC,document_id DESC
        LIMIT :limit
    """), {'source': source, 'id': document_id, 'limit': limit}).mappings()
    result = []
    for row in rows:
        item = dict(row)
        if document_id is None:
            item.pop('main_text')
        item.update(evidence_kind='institutional_document', person_id=None)
        result.append(item)
    return result


@router.get('/institutional-documents')
def documents(request: Request, source: Literal['eia', 'treasury', 'fed_policy'] | None = None,
              limit: Annotated[int, Query(ge=1, le=50)] = 20):
    """Latest saved institutional snapshots. Poll by document ID for this recent view."""
    return {'items': read(request, institutional_texts, source, limit, None)}


@router.get('/institutional-documents/{document_id}')
def document(request: Request, document_id: UUID):
    """Fetch the immutable extracted text by document ID."""
    rows = read(request, institutional_texts, None, 1, document_id)
    if not rows:
        raise HTTPException(404, detail={'code': 'institutional_document_not_found'})
    return rows[0]


def macro_series(conn, limit, snapshot_id=None, countries=None, indicators=None):
    return [dict(row) for row in conn.execute(text("""
        SELECT snapshot_id,country,indicator,dataset_vintage,payload,source_url,source_sha256,first_seen_at
        FROM (
          SELECT DISTINCT ON (indicator,country)
              snapshot_id,country,indicator,dataset_vintage,payload,source_url,source_sha256,first_seen_at
          FROM crawler_imf_series
          WHERE (CAST(:id AS uuid) IS NULL OR snapshot_id=:id)
            AND (CAST(:countries AS text[]) IS NULL OR country=ANY(CAST(:countries AS text[])))
            AND (CAST(:indicators AS text[]) IS NULL OR indicator=ANY(CAST(:indicators AS text[])))
          ORDER BY indicator,country,first_seen_at DESC,snapshot_id
        ) AS latest
        ORDER BY first_seen_at DESC,country,indicator
        LIMIT :limit
    """), {'limit': limit, 'id': snapshot_id, 'countries': countries, 'indicators': indicators}).mappings()]


@router.get('/macro-series')
def macro_list(request: Request, country: Literal['USA', 'CHN', 'HKG', 'JPN', 'GBR', 'DEU', 'FRA', 'IND'] | None = None,
               indicator: Literal['NGDP_RPCH', 'PCPIPCH', 'LUR', 'GGXWDG_NGDP'] | None = None):
    countries = [country] if country else None
    indicators = [indicator] if indicator else None
    return {'source': 'IMF', 'items': read(request, macro_series, len(COUNTRIES) * len(INDICATORS),
                                         None, countries, indicators)}


@router.get('/macro-series/{snapshot_id}')
def macro_detail(request: Request, snapshot_id: UUID):
    rows = read(request, macro_series, 1, snapshot_id)
    if not rows:
        raise HTTPException(404, detail={'code': 'macro_snapshot_not_found'})
    return rows[0]


def coverage_rows(conn):
    sec = {row['cik']: dict(row) for row in conn.execute(text(
        'SELECT cik,checked_at,status,detail FROM crawler_sec_runs'
    )).mappings()}
    counts = dict(conn.execute(text('SELECT cik,count(*) FROM crawler_sec_filings GROUP BY cik')).all())
    eia = conn.execute(text("""
        SELECT s.enabled, s.last_finished_at, s.pause_reason, s.last_result->>'status' AS last_status,
               (SELECT count(*) FROM web_documents WHERE source_key='eia') AS documents
        FROM speed_sources s WHERE s.source='eia'
    """)).mappings().one_or_none()
    imf = conn.execute(text('SELECT count(DISTINCT (indicator,country)),max(first_seen_at) FROM crawler_imf_series')).one()
    alert_counts = {row['source']: row for row in alerts.statuses(conn)}
    form4 = conn.execute(text("SELECT count(*) FROM crawler_sec_filings WHERE form='4' AND cik=ANY(:ciks)"),
                         {'ciks':[x.cik for x in ISSUERS if x.role=='issuer']}).scalar_one()
    return sec, counts, dict(eia) if eia else None, imf, alert_counts, form4


@router.get('/sec-status')
def sec_status(request:Request):
    def get_rounds(conn):
        rounds = [dict(row) for row in conn.execute(text("""SELECT DISTINCT ON (mode)
            mode,started_at,finished_at,status,reason,http_status,intended,checked,saved
            FROM crawler_sec_rounds ORDER BY mode,started_at DESC,round_id DESC""")).mappings()]
        schedule = dict(conn.execute(text("""SELECT
            CASE WHEN isfinite(next_at) THEN next_at END AS next_at,blocked_until,
            (SELECT max(finished_at) FROM crawler_sec_rounds
               WHERE mode='scheduled' AND status='completed') AS last_success_at
            FROM crawler_sec_schedule WHERE singleton""")).mappings().one())
        return rounds,schedule
    settings=request.app.state.settings
    rounds,schedule=read(request,get_rounds)
    return {'scheduled_enabled':settings.sec_discovery_enabled and bool(user_agent(settings)),
            'items':rounds,**schedule}


@router.get('/coverage')
def coverage(request: Request):
    """Show the actual coverage of all 84 catalog rows separately from configuration."""
    reports, counts, eia, imf, alert_counts, form4 = read(request, coverage_rows)
    issuers = {issuer.catalog_number: issuer for issuer in ISSUERS}
    rows = []
    for entry in load_manifest()['entries']:
        number = entry['number']
        row = {'number': number, 'name': entry['name'], 'reference_url': entry['original']['reference_url'],
               'coverage': 'candidate' if entry['original']['reference_url'] else 'source_url_missing'}
        if number in issuers:
            issuer = issuers[number]
            kind = 'sec_metadata' if issuer.role=='issuer' else f'sec_{issuer.role}_metadata'
            if not issuer.scheduled:
                kind = 'sec_institution_archive'
            row.update(coverage=kind if counts.get(issuer.cik) else 'sec_adapter_ready',
                       ticker=issuer.ticker, records=counts.get(issuer.cik, 0),
                       entry_url=issuer.url, last_check=reports.get(issuer.cik),filer_role=issuer.role,
                       records_url=f'/api/v1/crawler/filings?source_number={number}')
            if issuer.filer_name:
                row.update(filer_name=issuer.filer_name,scope_note=issuer.coverage_note)
            if number == 56:
                row['website_status'] = 'permission_pending'
                row['website_reason'] = 'Cboe 网站条款限制将网站内容保存到电子检索系统；SEC 申报接口独立。'
            if number == 82:
                row['website_status'] = 'access_denied'
                row['website_reason'] = 'CME 投资者关系订阅入口的访问检查返回 403；SEC 申报接口独立。'
        elif number == 2:
            row.update(coverage='limited_form_4', form='4', scope='configured_listed_issuers',
                       records=form4, records_url='/api/v1/crawler/filings?form=4')
        elif number == 49 and eia:
            row.update(coverage='html_body' if eia['documents'] else 'html_adapter_ready',
                       records=eia['documents'], evidence=eia, records_url='/api/v1/crawler/institutional-documents?source=eia',
                       notice_records=alert_counts['eia_today']['records'], notice_evidence=alert_counts['eia_today'],
                       notices_url='/api/v1/crawler/alerts?source=eia_today')
        elif number == 28:
            row.update(coverage='official_statistics' if imf[0] else 'statistics_adapter_ready',
                       records=imf[0], last_ingested_at=imf[1], entry_url=LANDING_URL,
                       records_url='/api/v1/crawler/macro-series')
        elif number in CATALOG_FEEDS:
            source_key = CATALOG_FEEDS[number].key
            evidence = alert_counts[source_key]
            kind = FEED_COVERAGE[source_key]
            row.update(coverage=kind if evidence['records'] else 'feed_adapter_ready',
                       records=evidence['records'], evidence=evidence,
                       records_url=f'/api/v1/crawler/alerts?source={source_key}')
            if number == 12:
                row['channels'] = [{'source': k, 'records': alert_counts[k]['records'],
                                    'records_url': f'/api/v1/crawler/alerts?source={k}'} for k in BLOOMBERG_PODCASTS]
                row['records'] = sum(item['records'] for item in row['channels'])
                row['records_url'] = '/api/v1/crawler/alerts?source=bloomberg_podcasts'
                if row['records']:
                    row['coverage'] = kind
            if source_key == 'pxs_research':
                row['scope_note'] = '首页最近更新，保留标题、页面日期和链接。'
            if source_key in NEW_PUBLISHERS:
                row.update(entry_url=CATALOG_FEEDS[number].index,
                           scope_note=NEW_PUBLISHERS[source_key][1])
                if not evidence['records'] and evidence['last_outcome'] in FEED_ACCESS_MESSAGES:
                    row['reason'] = FEED_ACCESS_MESSAGES[evidence['last_outcome']]
            if source_key == 'meta_collison_interview' and evidence['records']:
                row['transcript_url'] = META_INTERVIEW_TRANSCRIPT
            if source_key in BROKERS:
                broker = BROKERS[source_key]
                row.update(entry_url=broker.index, ticker=broker.code,
                           scope_note='公开公告列表，保留标题、公告日期和原始入口。')
        elif number in REVIEWED_BLOCKERS:
            state,reason,terms_url=REVIEWED_BLOCKERS[number]
            row.update(coverage=state,reason=reason)
            if terms_url:
                row['entry_url' if state == 'candidate_needs_confirmation' else 'terms_url'] = terms_url
            if number in REVIEWED_SOURCE_ENTRIES:
                row['entry_url'] = REVIEWED_SOURCE_ENTRIES[number]
            links = review_links(number)
            if links:
                row['review_links'] = links
        elif row['coverage'] == 'source_url_missing':
            row['reason'] = '请补充 INVESTAT 对应的原始文章链接或发布账号主页，用于确认采集来源。'
        rows.append(row)
    sec_ready = user_agent(request.app.state.settings) is not None
    return {'items': rows, 'catalog_entries': len(rows),
            'entries_with_records': sum(bool(row.get('records')) for row in rows),
            'sec_contact_configured': sec_ready,
            'sec_schedule_enabled': request.app.state.settings.sec_discovery_enabled and sec_ready}


class LookupQuestion(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, hide_input_in_errors=True)
    question: str = Field(min_length=1, max_length=250)
    limit: int = Field(default=5, ge=1, le=10)


def lookup_saved(conn, question, limit, sec_ready):
    scopes, form = resolve(conn, question)
    if not scopes or len(scopes) > 1:
        return {
            'status': 'needs_clarification', 'scope': None, 'items': [],
            'message': '请一次指定一个人物或来源，例如「EIA 最近爬了什么」，也可以问「最近新增了什么」。',
        }

    scope = scopes[0]
    status = 'no_records'
    message = '这个范围目前没有已采集记录。'
    reference_url = None
    links = []
    items = []
    filing_date_label = None
    source_date_order = scope.kind == 'institution' and scope.key == 'eia'

    if scope.kind in ('all', 'person', 'person_source'):
        people = select_public_records(conn, limit, None, scope.key if scope.kind == 'person' else None,
                                       'seen_desc', source_id=scope.key if scope.kind == 'person_source' else None)
        for row in people:
            items.append({
                'kind': 'public_record', 'title': row['title'], 'source_name': row['source_name'],
                'published_at': row['published_at'], 'page_date': row['page_date'],
                'first_seen_at': row['first_seen_at'], 'source_url': row['original_url'] or row['retrieved_url'],
                'archive_url': row['retrieved_url'] if row['provenance_type'] == 'third_party_archive' else None,
                'provenance_type': row['provenance_type'], 'verification_status': row['verification_status'],
                'detail_path': f"/api/v1/public-records/{row['record_id']}",
            })
    if scope.kind in ('all', 'institution'):
        for row in institutional_texts(conn, scope.key if scope.kind == 'institution' else None, limit + 1, None,
                                       date_order=source_date_order):
            if scope.kind == 'all' and row['source_key'] == 'fed_policy':
                continue  # Already represented by its feed notice and linked body.
            items.append({
                'kind': 'institutional_document', 'title': row['title'], 'source_name': row['source_key'].upper(),
                'published_at': row['published_at'], 'page_date': row['page_date'],
                'first_seen_at': row['first_observed_at'], 'source_url': row['url'],
                'detail_path': f"/api/v1/crawler/institutional-documents/{row['document_id']}",
            })
    if scope.kind in ('all', 'alerts', 'alert_group'):
        alert_key = scope.key if scope.kind == 'alerts' else None
        group = scope.key if scope.kind == 'alert_group' else None
        source_date_order = group is not None or alert_key in BROKERS or alert_key in NEW_PUBLISHERS
        for row in alerts.read_rows(conn, alert_key, limit + 1, date_order=source_date_order, sources=group):
            if row['source']=='eia_today' and any(item['source_url']==row['url'] for item in items):
                continue
            is_research_index = row['source'] == 'pxs_research'
            broker = BROKERS.get(row['source'])
            publisher = NEW_PUBLISHERS.get(row['source'])
            items.append({
                'kind': 'feed_notice', 'title': row['title'],
                'source_name': broker.name if broker else (publisher[0] if publisher else
                    ('PXS Research' if is_research_index else row['source'])),
                'evidence_kind': row['evidence_kind'],
                'editorial_date': is_research_index,
                'published_at': row['published_at'], 'page_date': row['page_date'],
                'first_seen_at': row['first_seen_at'], 'source_url': row['url'],
                'source_index_url': broker.index if broker else (
                    FEEDS['allin_episodes'].index if row['source'] == 'allin_episodes' else None),
                **({'transcript_url': META_INTERVIEW_TRANSCRIPT} if row['source'] == 'meta_collison_interview' else {}),
                'sample_kind': row['sample_kind'], 'body_status': row['body_status'],
                'detail_path': row['detail_path'],
            })
    if scope.kind in ('all', 'macro'):
        countries, indicators = macro_filters(question) if scope.kind == 'macro' else ([], [])
        for row in macro_series(conn, limit + 1, None, countries or None, indicators or None):
            items.append({
                'kind': 'macro_series', 'title': f"{COUNTRIES[row['country']]} · {INDICATORS[row['indicator']]}",
                'source_name': f"IMF · {row['dataset_vintage']}", 'source_url': row['source_url'],
                'display_url': f"https://www.imf.org/external/datamapper/{row['indicator']}@WEO/{row['country']}",
                'first_seen_at': row['first_seen_at'], 'published_at': row['payload'].get('published_at'),
                'source_format': row['payload'].get('source_format'), 'page_date': None,
                'detail_path': f"/api/v1/crawler/macro-series/{row['snapshot_id']}",
            })
    if scope.kind in ('all', 'filings'):
        issuer = BY_NUMBER.get(scope.key) if scope.kind=='filings' else None
        filed_from = filed_to = None
        if scope.kind == 'filings':
            years = re.search(r'(?<![A-Za-z0-9])((?:19|20)\d{2})(?![A-Za-z0-9])'
                              r'(?:\s*年?\s*(?:至|到|[-–—~～])\s*((?:19|20)\d{2})(?![A-Za-z0-9]))?',
                              question)
            if years:
                start_year = int(years[1])
                end_year = int(years[2]) if years[2] else start_year
                if end_year < start_year:
                    return {'status':'needs_clarification','scope':scope.label,'items':[],
                            'message':'请先填写较早的申报年份，再填写较晚的年份。'}
                filed_from, filed_to = date(start_year, 1, 1), date(end_year, 12, 31)
                filing_date_label = f'{start_year} 年' if start_year == end_year else f'{start_year}–{end_year} 年'
                message = f'本机暂无符合 {filing_date_label}申报日期的记录。'
        window = 'history' if scope.kind=='filings' and re.search(r'回补|回補|\bbackfill\b',question,re.I) else (
            'regular' if scope.kind=='all' else 'all')
        report_forms = None
        if scope.kind=='filings' and not form:
            annual=('10-K','10-K/A','20-F','20-F/A','40-F','40-F/A')
            quarterly=('10-Q','10-Q/A')
            wants_annual = bool(re.search(r'年报|年報|年度报告|年度報告|\bannual reports?\b',question,re.I))
            wants_quarterly = bool(re.search(r'季报|季報|季度报告|季度報告|\bquarterly reports?\b',question,re.I))
            if not wants_annual and not wants_quarterly and re.search(r'财报|財報',question):
                wants_annual = wants_quarterly = True
            if wants_annual or wants_quarterly:
                report_forms=list((annual if wants_annual else ())+(quarterly if wants_quarterly else ()))
            elif re.search(r'持仓|持倉|(?<![a-z0-9])13f(?![a-z0-9])',question,re.I):
                report_forms=sorted(HOLDINGS_FORMS)
        eligible = [issuer.cik] if issuer else (
            [x.cik for x in ISSUERS if x.role=='issuer'] if scope.kind=='filings' and form=='4' else None)
        if scope.kind == 'all':
            eligible = [entry.cik for entry in SCHEDULED_ISSUERS]
        for row in select_filings(conn, 0, issuer.cik if issuer else None, form, limit + 1,
                                  window, recent=True, forms=report_forms,eligible_ciks=eligible,
                                  filed_from=filed_from, filed_to=filed_to):
            filer = BY_CIK[row['cik']]
            items.append({
                'kind': 'filing_metadata', 'title': f"{filer.ticker or filer.filer_name} · {row['form']}", 'source_name': 'SEC EDGAR',
                'published_at': None, 'page_date': row['filed_on'], 'first_seen_at': row['first_seen_at'],
                'source_url': row['primary_url'], 'accepted_at': row['accepted_at'], 'accession': row['accession'],
                'collection_kind':row['collection_kind'],'form_label':form_label(row['form']),
                'filer_role':filer.role,'catalog_number':filer.catalog_number,'archive_only':not filer.scheduled,
            })
        if scope.kind == 'filings' and not items and not sec_ready:
            status, message = 'contact_required', '这个范围暂无申报入库，当前还未配置 SEC 采集联系邮箱。'
    if scope.kind == 'candidate':
        status, message = 'source_pending', '这个来源已登记，采集尚未接通。'
    if scope.kind == 'macro' and not items:
        message = '本机还没有所查地区与指标的 IMF 数据。'
        reference_url = LANDING_URL
    if scope.kind == 'missing_url':
        status, message = 'source_url_missing', '原始目录缺少网址。请提供 INVESTAT 对应的原始文章链接或发布账号主页。'
    if scope.kind == 'alerts' and scope.key in NEW_PUBLISHERS and not items:
        reference_url = FEEDS[scope.key].index
        outcome = alerts.source_state(conn, scope.key)['last_outcome']
        if outcome in FEED_ACCESS_MESSAGES:
            status, message = 'source_pending', FEED_ACCESS_MESSAGES[outcome]
    if scope.kind == 'reviewed_blocker':
        status,message,review_url=REVIEWED_BLOCKERS[scope.key]
        links = review_links(scope.key)
        reference_url=REVIEWED_SOURCE_ENTRIES.get(scope.key) or next(
            entry['original']['reference_url'] for entry in load_manifest()['entries']
            if entry['number']==scope.key)
        if status in ('probe_failed', 'candidate_needs_confirmation'):
            reference_url = review_url
    if scope.kind == 'unknown_number':
        status, message = 'source_not_in_catalog', '目录目前只有第 1 至第 84 项。'
    if items:
        if scope.kind != 'filings' and not source_date_order:
            items.sort(key=lambda item: item['first_seen_at'], reverse=True)
        order_label = '首次采集时间'
        if scope.kind == 'filings':
            order_label = '申报日期'
        elif source_date_order:
            order_label = '公告日期' if scope.key in BROKERS else '来源标注日期'
        status, message = 'found', f'按{order_label}倒序显示已保存的 {min(limit, len(items))} 条记录。'
        if filing_date_label:
            message = f'申报日期范围为 {filing_date_label}。{message}'
        if scope.kind=='filings' and issuer and issuer.coverage_note:
            message += issuer.coverage_note
        if scope.kind == 'alert_group':
            message += NEW_PUBLISHERS[group[0]][1]
        if scope.kind == 'alerts' and alert_key in NEW_PUBLISHERS:
            message += NEW_PUBLISHERS[alert_key][1]
    return {
        'status': status, 'scope': scope.label, 'items': items[:limit], 'message': message,
        'has_more': len(items) > limit,
        'reference_url':reference_url,
        **({'review_links': links} if links else {}),
    }


@router.post('/lookup', summary='用自然语言查询 A2 已采集的数据')
def lookup(request: Request, body: LookupQuestion):
    return read(request, lookup_saved, body.question, body.limit,
                user_agent(request.app.state.settings) is not None)
