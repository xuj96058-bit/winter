"""Read A2 changes from a local API, log receipt, then commit the cursor."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

import httpx

API = '/api/v1/crawler/alerts'


def local_origin(value):
    p = urlsplit(value)
    if (p.scheme != 'http' or p.hostname not in ('127.0.0.1','localhost','::1')
            or p.username is not None or p.password is not None or p.path not in ('','/')
            or p.query or p.fragment):
        raise argparse.ArgumentTypeError('Use a local HTTP origin without path or credentials.')
    return value.rstrip('/')


def save_cursor(path, cursor):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(cursor+'\n', encoding='utf8')
    os.replace(temporary, path)


def stamp():
    return datetime.now(timezone.utc)


def capture(client, state, receipts, wait):
    deadline = time.monotonic() + wait
    cursor = state.read_text(encoding='utf8').strip() if state.exists() else None
    count, failures = 0, 0
    while True:
        try:
            if cursor is None:
                data = client.get(API+'/state')
                data.raise_for_status()
                cursor = data.json()['cursor']
                save_cursor(state,cursor)
            data = client.get(API+'/changes', params={'after':cursor})
            when = stamp()
            if data.status_code == 409:
                print('Cursor is no longer valid. Resync history before saving a new cursor.')
                return 2
            data.raise_for_status()
        except httpx.HTTPError as error:
            if isinstance(error,httpx.HTTPStatusError) and error.response.status_code not in (429,502,503,504):
                raise
            failures += 1
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(5,remaining))
            continue
        page = data.json()
        for item in page['items']:
            with receipts.open('a',encoding='utf8') as out:
                out.write(json.dumps(receipt(item,when),ensure_ascii=False)+'\n')
                out.flush()
                os.fsync(out.fileno())
            # A crash after writing the receipt may replay the same cursor.
            cursor = item['cursor']
            save_cursor(state,cursor)
            count += 1
        if not page['has_more']:
            remaining=deadline-time.monotonic()
            if remaining<=0:
                break
            time.sleep(min(1,remaining))
    print(json.dumps({'received':count,'cursor':cursor,'temporary_errors':failures}))
    return 0 if cursor is not None else 1


def receipt(item, received):
    detected = datetime.fromisoformat(item['first_seen_at'].replace('Z','+00:00'))
    queued = datetime.fromisoformat(item['queued_at'].replace('Z','+00:00'))
    return {'notice_id': item['notice_id'], 'kind': item['kind'], 'source': item['source'],
            'release_key': item['release_key'], 'position': item['cursor'], 'url': item['url'],
            'sample_kind': item['sample_kind'], 'source_marked_published_at': item['published_at'],
            'time_precision': item['precision'], 'first_seen_at': detected.isoformat(),
            'queued_at': queued.isoformat(), 'client_received_at': received.isoformat(),
            'first_seen_to_receipt_ms': round((received-detected).total_seconds()*1000, 3),
            'queue_to_receipt_ms': round((received-queued).total_seconds()*1000, 3)}


def compare(pairs, rows):
    en = {}
    for row in rows:
        if row['source'] == 'hkma_en' and row['kind'] == 'notice' and row['sample_kind'] == 'live':
            en.setdefault(row['notice_id'], row)
    matches = []
    for pair in pairs:
        row = en.get(pair['english_id'])
        if not row or pair['status'] != 'live_pair':
            continue
        observed = datetime.fromisoformat(pair['chinese_first_seen'].replace('Z','+00:00'))
        received = datetime.fromisoformat(row['client_received_at'])
        matches.append({'release_key': pair['release_key'], 'english_receipt': row['client_received_at'],
                        'chinese_first_seen': pair['chinese_first_seen'],
                        'chinese_observed_minus_english_receipt_seconds': round((observed-received).total_seconds(),3),
                        'delivery_of_original_read': 'original' if 0 <= row['queue_to_receipt_ms'] <= 15000 else 'delayed_or_replayed',
                        'check_window_overlap': pair['check_window_overlap']})
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=local_origin, default='http://127.0.0.1:8000')
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--receipts', type=Path, required=True)
    parser.add_argument('--compare', action='store_true', help='Compare already recorded English receipts with HKMA pairs.')
    parser.add_argument('--wait', type=int, default=0, metavar='SECONDS', help='Finite local observation, up to 24 hours.')
    args = parser.parse_args()
    if not 0 <= args.wait <= 86400:
        parser.error('wait must be between 0 and 86400 seconds')
    with httpx.Client(base_url=args.base, timeout=8, trust_env=False) as client:
        if args.compare:
            data = client.get(API+'/pairs',params={'limit':100}); data.raise_for_status()
            rows = [json.loads(line) for line in args.receipts.read_text(encoding='utf8').splitlines()] if args.receipts.exists() else []
            print(json.dumps({'items':compare(data.json()['items'],rows)},ensure_ascii=False,indent=2))
            return 0
        return capture(client, args.state, args.receipts, args.wait)


if __name__ == '__main__':
    raise SystemExit(main())
