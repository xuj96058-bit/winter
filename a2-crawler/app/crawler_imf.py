"""Import a bounded subset of IMF public DataMapper WEO observations."""
import argparse
import json
import math
import re
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import PROJECT_ROOT, Settings
from app.source_catalog import execute
from app.web_http import FetchError, Reader

COUNTRIES = {'USA': '美国', 'CHN': '中国', 'HKG': '香港', 'JPN': '日本',
             'GBR': '英国', 'DEU': '德国', 'FRA': '法国', 'IND': '印度'}
INDICATORS = {'NGDP_RPCH': '实际 GDP 增长率', 'PCPIPCH': '平均消费者价格通胀率',
              'LUR': '失业率', 'GGXWDG_NGDP': '一般政府总债务占 GDP 比重'}
YEARS = range(2023, 2032)
LANDING_URL = 'https://www.imf.org/external/datamapper/datasets/WEO'
HOST = 'www.imf.org'
# v2 may return the entire indicator even if the request specifies filters.
# Request one documented indicator, then strictly scope the extracted rows locally.
URLS = {code: f'https://{HOST}/external/datamapper/api/v2/{code}' for code in INDICATORS}


class Endpoint:
    key = 'imf-datamapper'
    host = HOST
    allowed = frozenset({f'https://{HOST}/robots.txt', *URLS.values()})

    def url(self, url):
        if url not in self.allowed:
            raise FetchError('url_outside_imf_allowlist')
        return url


def parse(page, indicator):
    try:
        data = json.loads(page.body)
        meta = data['indicators'][indicator]
        values = data['values'][indicator]
        vintage = meta['source']
        unit = meta['unit']
        projection_start = meta['projection-year']
        if (data['api']['version'] != '2' or meta['dataset'] != 'WEO' or
                not isinstance(vintage, str) or not re.fullmatch(r'World Economic Outlook \([A-Za-z]+ \d{4}\)', vintage) or
                not isinstance(unit, str) or not unit or type(projection_start) is not int or
                not 1980 <= projection_start <= 2100):
            raise ValueError
        if not isinstance(values, dict):
            raise ValueError
        rows = []
        for country in COUNTRIES:
            series = values.get(country)
            if series is None:
                continue
            if not isinstance(series, dict):
                raise ValueError
            observations = {}
            for year in YEARS:
                value = series.get(str(year))
                if value is None:
                    continue
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError
                observations[str(year)] = value
            if not observations:
                continue
            rows.append({
                'indicator': indicator, 'country': country, 'dataset_vintage': vintage,
                'projection_start': projection_start, 'unit': unit, 'observations': observations,
            })
        if not rows:
            raise ValueError
        return rows
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError):
        raise ValueError('invalid_imf_datamapper_payload') from None


def save(conn, snapshots):
    saved = 0
    for page, payload in snapshots:
        canonical = json.dumps(payload, sort_keys=True, allow_nan=False)
        snapshot_id = uuid5(NAMESPACE_URL, 'imf-datamapper:' + canonical)
        saved += conn.execute(text("""
            INSERT INTO crawler_imf_series
                (snapshot_id,indicator,country,dataset_vintage,payload,source_url,source_sha256,first_seen_at)
            VALUES (:id,:indicator,:country,:dataset_vintage,CAST(:payload AS jsonb),:url,:sha,:observed)
            ON CONFLICT (snapshot_id) DO NOTHING
        """), {**payload, 'id': snapshot_id, 'payload': canonical, 'url': page.url,
                'sha': page.sha256, 'observed': page.fetched_at}).rowcount
    return saved


def collect(settings, dry_run=False, indicators=None):
    selected = tuple(dict.fromkeys(indicators or URLS))
    with Reader(Endpoint(), cache_dir=PROJECT_ROOT / '.runtime' / 'crawler-imf',
                content_types=('application/json',), max_requests=len(selected) + 2, max_seconds=60) as reader:
        snapshots = []
        missing = []
        for indicator in selected:
            page = reader.fetch(URLS[indicator])
            rows = parse(page, indicator)
            missing.extend({'indicator': indicator, 'country': code}
                           for code in COUNTRIES.keys() - {row['country'] for row in rows})
            snapshots.extend((page, payload) for payload in rows)
        saved = 0 if dry_run else execute(settings, save, snapshots)
    return {'source': 'imf', 'status': 'validated' if dry_run else 'completed',
            'series_checked': len(snapshots), 'series_saved': saved,
            'missing_series': sorted(missing, key=lambda row: (row['indicator'], row['country'])),
            'vintages': sorted({p['dataset_vintage'] for _, p in snapshots})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--indicator', choices=INDICATORS, action='append', help='Check only the selected WEO indicator(s).')
    args = parser.parse_args()
    try:
        result, code = collect(Settings(), args.dry_run, args.indicator), 0
    except FetchError as error:
        status = re.fullmatch(r'http_status_(\d{3})', str(error))
        result, code = {'status': 'source_unavailable', 'reason': str(error),
                        'http_status': int(status.group(1)) if status else error.http_status}, 1
    except (ValueError, SQLAlchemyError, OSError):
        result, code = {'status': 'collection_failed', 'reason': 'payload_or_storage_requires_review'}, 1
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
