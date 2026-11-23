"""Read and subscribe to committed A2 official notices."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.alert_sources import BLOOMBERG_PODCASTS
from app.api.content_stream import cursor, events, parse_cursor, reset_reason
from app.api.crawler import read
from app.repositories import crawler_alerts as repo

router = APIRouter(prefix='/api/v1/crawler/alerts', tags=['A2 快讯'])
Source = Literal['fed_policy','ecb_press','hkma_en','hkma_zh','fraunhofer_ipt','macrovoices','pxs_research',
                 'guotai_haitong','tianfeng_securities','guosen_securities','bcg_podcast',
                 'mckinsey_podcast','rhodium_cim','kuveyt_portfoy','zerohedge_rss','macro_roundup','eia_today',
                 'allin_episodes','a16z_show','sohu_data_elements','haver_economy','gartner_newsroom',
                 'bloomberg_odd_lots','bloomberg_surveillance','bloomberg_podcasts','meta_collison_interview']


@router.get('')
def history(request: Request, source: Source | None = None,
            limit: Annotated[int, Query(ge=1, le=100)] = 20, before: UUID | None = None):
    sources = BLOOMBERG_PODCASTS if source == 'bloomberg_podcasts' else None
    feed = source if sources is None else None

    def select(c):
        if before and not repo.read_rows(c, feed, 1, notice_id=before, sources=sources):
            raise HTTPException(422, detail={'code': 'invalid_alert_history_cursor'})
        return repo.read_rows(c, feed, limit+1, before, sources=sources)
    values = read(request, select)
    return {'items': values[:limit], 'next_before': values[limit-1]['notice_id'] if len(values)>limit else None}


@router.get('/sources')
def sources(request: Request):
    return {'items': read(request, repo.statuses),
            'continuous_configured': request.app.state.settings.alert_monitor_enabled
                                     and request.app.state.settings.fast_discovery_enabled}


@router.get('/pairs')
def pairs(request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 20):
    return {'pairing': 'hkma_official_release_number',
            'publication_lead_verified': False,
            'items': read(request, repo.pairs, limit)}


@router.get('/checks')
def checks(request: Request):
    return {'window_hours': 24, 'items': read(request, repo.check_summary)}


def _batch(settings, after=None):
    try:
        return repo.batch(settings, after)
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, detail={'code': 'alert_stream_unavailable'}) from None


@router.get('/state')
def state(request: Request):
    result = _batch(request.app.state.settings)
    return {'cursor': cursor(result['epoch'], result['head']),
            'replay_floor': cursor(result['epoch'], result['floor']),
            'retained_limit': repo.RETAIN, 'poll_seconds': 1}


@router.get('/changes')
def changes(request: Request, after: Annotated[str, Query(max_length=52)]):
    position = parse_cursor(after)
    result = _batch(request.app.state.settings, position)
    reason = reset_reason(result, position)
    if reason:
        raise HTTPException(409, detail={'code': reason, 'cursor': cursor(result['epoch'], result['head'])})
    items = [{'cursor': cursor(result['epoch'], item['position']),
              **{key: value for key,value in item.items() if key != 'position'}} for item in result['items']]
    next_cursor = items[-1]['cursor'] if items else after
    return {'items': items, 'next_cursor': next_cursor,
            'has_more': bool(result['items'] and result['items'][-1]['position'] < result['head'])}


@router.get('/stream', response_class=StreamingResponse)
async def stream(request: Request, after: str | None = Query(default=None, max_length=52),
                 last_event_id: str | None = Header(default=None, max_length=52)):
    position = parse_cursor(last_event_id if last_event_id is not None else after)
    result = await run_in_threadpool(_batch, request.app.state.settings, position)
    return StreamingResponse(events(request, result, position, loader=repo.batch, event_name='alert'),
        media_type='text/event-stream', headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@router.get('/{notice_id}')
def detail(request: Request, notice_id: UUID):
    rows = read(request, repo.read_rows, None, 1, None, notice_id)
    if not rows:
        raise HTTPException(404, detail={'code': 'alert_not_found'})
    return rows[0]
