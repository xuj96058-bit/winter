"""Standalone acceptance using the public, local A2 consumer interfaces."""
import argparse
import json
from pathlib import Path

import httpx

from app.core.config import Settings
from app.monitor_speed import run_source

PERSON_SOURCES = ('ecb', 'fed', 'trump')


def read(client, path, **params):
    response = client.get('/api/v1' + path, params=params)
    response.raise_for_status()
    return response.json()


def source_snapshots(client):
    rows = read(client, '/monitoring-status')['items']
    results = {}
    for row in rows:
        key = row['source']
        saved = row['latest_saved']
        person = {'person': row['person_name'], 'person_id': row['person_id'],
                  'status': row['status'], 'last_checked_at': row['last_checked_at'],
                  'check_result': row['last_check_result'], 'latest_saved': None}
        results.setdefault(key, []).append(person)
        if not saved or not saved['event_id'] or not saved['version_id']:
            continue
        version = read(client, f"/events/{saved['event_id']}/versions/{saved['version_id']}")
        data = version['payload']
        if version['version_id'] != saved['version_id'] or data['person_id'] != row['person_id']:
            raise ValueError('Saved monitoring record and version do not match')
        person['latest_saved'] = {
            'record_id': saved['record_id'], 'event_id': saved['event_id'], 'version_id': saved['version_id'],
            'title': data['title'], 'published_at': data['published_at'], 'page_date': data['page_date'],
            'first_seen_at': saved['first_seen_at'], 'url': data['original_url'] or data['retrieved_url'],
            'body_characters': len(data['main_text'] or ''), 'snapshot_hash': version['snapshot_hash'],
            'provenance_type': data['provenance_type'],
        }
    return results


def replay_latest(client, state):
    """Read one already committed SSE event and its exact version."""
    epoch, raw_head = state['cursor'].split(':')
    head = int(raw_head)
    if head <= int(state['replay_floor'].split(':')[1]):
        return {'status': 'no_retained_event'}
    with client.stream('GET', '/api/v1/content-stream', params={'after': f'{epoch}:{head-1}'}) as response:
        response.raise_for_status()
        event_type, event_id = None, None
        for line in response.iter_lines():
            if line.startswith('event: '):
                event_type = line.removeprefix('event: ')
            elif line.startswith('id: '):
                event_id = line.removeprefix('id: ')
            elif line.startswith('data: ') and event_type == 'content':
                payload = json.loads(line.removeprefix('data: '))
                break
            elif line.startswith('data: ') and event_type in ('reset', 'unavailable'):
                return {'status': event_type}
        else:
            return {'status': 'stream_ended'}
    item = read(client, f"/events/{payload['event_id']}/versions/{payload['version_id']}")
    if item['version_id'] != payload['version_id'] or event_id != state['cursor']:
        raise ValueError('Incremental event identity differs from requested position')
    return {'status': 'replayed', 'cursor': event_id, 'event_id': payload['event_id'],
            'version_id': item['version_id'], 'snapshot_hash': item['snapshot_hash'],
            'body_characters': len(item['payload']['main_text'] or '')}


def demo(settings, check_now):
    with httpx.Client(base_url=f'http://127.0.0.1:{settings.port}', timeout=10, trust_env=False,
                      follow_redirects=False) as client:
        before = source_snapshots(client)
        start = read(client, '/content-stream/state')
        rounds = [run_source(settings, key) for key in PERSON_SOURCES] if check_now else []
        after = source_snapshots(client)
        end = read(client, '/content-stream/state')
        coverage = read(client, '/crawler/institutional-documents', source='eia', limit=1)['items']
        eia = read(client, '/crawler/institutional-documents/'+coverage[0]['document_id']) if coverage else None
        eia_sample = {'document_id': eia['document_id'], 'url': eia['url'],
                      'body_characters': len(eia['main_text'])} if eia else None
        return {'source_versions_before': before, 'source_versions_after': after, 'rounds': rounds,
                'stream_before': start['cursor'], 'stream_after': end['cursor'],
                'historical_consumer_replay': replay_latest(client, end), 'eia_sample': eia_sample,
                'live_publication_latency_verified': False, 'team_integration_verified': False, 'model_requests': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-now', action='store_true', help='Run one eligible check per person source.')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error('Choose a new output path')
    result = demo(Settings(), args.check_now)
    with args.out.open('x', encoding='utf8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, default=str)
    print(json.dumps({'saved': str(args.out),
                      'rounds': {r['source']: r['status'] for r in result['rounds']},
                      'historical_replay': result['historical_consumer_replay']['status']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
