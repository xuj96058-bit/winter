"""Save reviewed public announcement metadata after the source page renders."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

from app.web_http import FetchError, Page


@dataclass(frozen=True)
class Broker:
    number: int
    name: str
    code: str
    market: str
    organization: str | None = None

    @property
    def host(self):
        return 'www.cninfo.com.cn' if self.organization else 'www.sse.com.cn'

    @property
    def index(self):
        if self.organization:
            return (f'https://{self.host}/new/disclosure/stock?'
                    f'orgId={self.organization}&stockCode={self.code}')
        return (f'https://{self.host}/assortment/stock/list/info/announcement/index.shtml?'
                f'productId={self.code}')


BROKERS = {
    'guotai_haitong': Broker(61, '国泰海通证券', '601211', 'sse', 'qsgn0000116'),
    'tianfeng_securities': Broker(73, '天风证券', '601162', 'sse'),
    'guosen_securities': Broker(77, '国信证券', '002736', 'szse', '9900004734'),
}


def disclosure_link(broker, raw_url, stamp):
    if not isinstance(raw_url, str) or len(raw_url) > 600 or re.search(r'[\\\x00-\x1f\x7f]', raw_url):
        return None
    parsed = urlsplit(urljoin(broker.index, raw_url))
    if parsed.scheme != 'https' or parsed.fragment:
        return None
    if not broker.organization:
        roots = r'/(?:disclosure/listedinfo/announcement/c/new/\d{4}-\d{2}-\d{2}|stock/disclosure/announcement/c/\d{6})'
        digits = stamp.replace('-', '')
        if (parsed.netloc == 'static.sse.com.cn' and not parsed.query and
                re.fullmatch(rf'{roots}/{broker.code}_{digits}(?:_[A-Za-z0-9]+)?\.pdf', parsed.path)):
            return parsed.geturl(), Path(parsed.path).stem
        return None
    if parsed.netloc != broker.host or parsed.path != '/new/disclosure/detail':
        return None
    pairs = parse_qsl(parsed.query, strict_parsing=True, max_num_fields=5)
    params = dict(pairs)
    expected = {'plate': broker.market, 'orgId': broker.organization, 'stockCode': broker.code,
                'announcementId': params.get('announcementId', ''), 'announcementTime': stamp}
    if len(pairs) == len(expected) and params == expected and re.fullmatch(r'\d{10}', expected['announcementId']):
        return f'https://{broker.host}{parsed.path}?{urlencode(expected, quote_via=quote)}', expected['announcementId']
    return None


def parse(broker, raw):
    records = json.loads(raw)
    if not isinstance(records, list) or not 1 <= len(records) <= 30:
        raise ValueError('invalid_disclosure_window')
    result = {}
    for row in records:
        stamp, title = row['date'], row['title']
        if row['code'] != broker.code or row.get('organization') != broker.organization:
            raise ValueError('disclosure_issuer_mismatch')
        if (not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?: (?:[01][0-9]|2[0-3]):[0-5][0-9])?', stamp) or
                not isinstance(title, str) or not 0 < len(title.strip()) <= 600):
            raise ValueError('invalid_disclosure_metadata')
        link = disclosure_link(broker, row['url'], stamp)
        if not link:
            continue
        url, release_key = link
        result.setdefault(release_key, dict(title=title.strip(), url=url, published_at=None,
                                            page_date=date.fromisoformat(stamp[:10]),
                                            precision='day', release_key=release_key))
    if not result:
        raise ValueError('no_reviewed_disclosures')
    return list(result.values())


def render(broker, cache_dir, *, proxy=None):
    script = Path(__file__).with_suffix('.cjs')
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    try:
        command = ['node', str(script), broker.index, broker.code]
        if proxy:
            command.append(proxy)
        process = subprocess.run(command, capture_output=True, timeout=40, **options)
    except FileNotFoundError:
        raise FetchError('browser_runtime_missing') from None
    except subprocess.TimeoutExpired:
        raise FetchError('browser_timeout') from None
    if process.returncode:
        reason = process.stderr.decode('ascii', 'ignore').strip()
        status = re.fullmatch(r'browser_http_(\d{3})', reason)
        if status:
            raise FetchError('browser_source_unavailable', http_status=int(status[1]))
        raise FetchError(reason if reason in ('browser_runtime_missing', 'browser_timeout',
                                               'browser_data_unavailable', 'browser_request_budget')
                         else 'browser_launch_failed')
    if not 0 < len(process.stdout) <= 128_000:
        raise FetchError('invalid_browser_output')
    raw = process.stdout
    # Commit only validated inventories, stored separately from the page-shell cache.
    items = parse(broker, raw)
    digest = sha256(raw).hexdigest()
    archive = cache_dir / 'rendered-disclosures'
    archive.mkdir(parents=True, exist_ok=True)
    try:
        with (archive / f'{digest}.json').open('xb') as stream:
            stream.write(raw)
    except FileExistsError:
        pass
    return Page(broker.index, raw, digest, datetime.now(timezone.utc), 'browser_rendered'), items
