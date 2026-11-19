"""Frozen, paired 2025 news replay through Earlywinter's actual sector workflow.

Explicit execution is required for paid requests. Credentials are accepted only
from the current process environment. No orders reach a broker.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from early_winter.sector_opportunities import SECTORS, OpportunityStore, run_cycle
from early_winter.sector_service import SectorModel, digest, timestamp
from early_winter.sector_knowledge import build_method_context, validate_method_context
from early_winter.workbench.research_api import Budget, write_json

PROFILES = ('baseline', 'skills_v1')
EXECUTION_POLICY = (
    'Paper trading only, initial USD100000; eleven fixed US sector ETFs. Long-only, '
    'no margin, no shorting. overweight means target20% of portfolio NAV known at '
    'this decision, underweight means close an existing holding, observe means '
    'retain existing shares. No recommendation also retains holdings. Execute '
    'strictly after this decision at the next session open; sells precede '
    'cash-constrained pro-rata buys. Costs5bps commission plus5bps slippage per '
    'side. Any unfulfilled entry condition must use observe, not overweight. '
    'Do not fabricate a valuation from prices. Dividend receivables are part of '
    'NAV but cannot fund purchases without a verified payment date. No trade quota.'
)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_events(news):
    """React when each dated cohort batch becomes available, in time order.

    The first observed batch in each month also reviews every sector. Nothing
    selects event days using later returns, later news content, or hindsight.
    """
    groups = {}
    for item in news:
        available = max(timestamp(item['published_at']), timestamp(item['available_at']))
        if available.year == 2025:
            groups.setdefault(available.isoformat(), []).append(item['id'])
    events, seen_months = [], set()
    for cutoff, ids in sorted(groups.items()):
        month = cutoff[:7]
        events.append({'as_of': cutoff, 'trigger_ids': sorted(ids), 'monthly_review': month not in seen_months})
        seen_months.add(month)
    return events


def news_at(news, event):
    cutoff = timestamp(event['as_of'])
    # Entire available frozen archive may be selected by the existing bounded
    # production selector; no later publication is sent to it.
    visible = []
    for item in news:
        if max(timestamp(item['published_at']), timestamp(item['available_at'])) > cutoff:
            continue
        row = deepcopy(item)
        # A fixed common excerpt prevents the richer treatment history from
        # triggering different source truncation in the production context cap.
        # The complete frozen record remains in data/news.json, separately hashed.
        row['text'] = item['text'][:1000]
        row['is_trigger'] = item['id'] in event['trigger_ids']
        provenance = row.get('provenance', {})
        if not isinstance(provenance, dict):
            provenance = {'original': provenance}
        row['provenance'] = {**provenance, 'replay_excerpt_chars': len(row['text']),
                             'full_frozen_text_chars': len(item['text']),
                             'full_frozen_text_sha256': hashlib.sha256(item['text'].encode()).hexdigest()}
        visible.append(row)
    return visible


def prices_at(prices, as_of):
    """Price features calculated only after slicing visible bars and actions."""
    cutoff = timestamp(as_of)
    out = {}
    for sector, ticker in SECTORS.items():
        rows = [r for r in prices[ticker] if timestamp(r['close_at']) <= cutoff]
        if not rows:
            continue
        last = rows[-1]
        returns = {}
        for horizon in (30, 90, 180):
            target = (date.fromisoformat(last['date']) - timedelta(days=horizon)).isoformat()
            earlier = next((r for r in reversed(rows) if r['date'] <= target), None)
            if earlier:
                # Apply only splits that have already happened by this cutoff.
                factor = math.prod(float(r.get('split', 1) or 1) for r in rows
                                   if earlier['date'] < r['date'] <= last['date'])
                returns[str(horizon)] = round((last['close'] * factor / earlier['close'] - 1) * 100, 4)
            else:
                returns[str(horizon)] = None
        content = {'symbol': ticker, 'last_session': last['date'], 'close': last['close'],
                   'prior_calendar_day_price_returns_pct': returns,
                   'basis': 'As-traded daily close; past returns correct only for splits already effective by as_of; dividends excluded.',
                   'valuation': 'No dated valuation multiple, consensus or price target supplied.'}
        pid = 'P-' + ticker + '-' + last['date']
        out[sector] = {'id': pid, 'source_id': pid, 'as_of': last['close_at'], 'proxy': ticker,
                       'text': json.dumps(content, ensure_ascii=False), 'price_status': 'known',
                       'valuation_status': 'unknown', 'url': f'https://finance.yahoo.com/quote/{ticker}/history/',
                       'provenance': {'kind': 'historical_price_reconstruction', 'visible_data_sha256': digest(content)},
                       'reconstruction': True}
    return out


def runtime_hashes():
    names = ['sector_skills.py', 'sector_service.py', 'sector_opportunities.py', 'sector_backtest.py',
             'sector_knowledge.py', 'sector_transport.py', 'workbench/research_api.py']
    files = {name: sha(ROOT / 'src/early_winter' / name) for name in names}
    files['scripts/run_sector_skill_backtest.py'] = sha(__file__)
    return files


def prepare(args):
    from early_winter.sector_backtest import BacktestConfig
    news, prices = read(args.data_dir / 'news.json'), read(args.data_dir / 'prices_flat.json')
    events = build_events(news)
    if not events or any(timestamp(n['available_at']) < timestamp(n['published_at']) for n in news):
        raise ValueError('Invalid dated news corpus')
    if set(n['published_at'][:7] for n in news) != {f'2025-{m:02}' for m in range(1, 13)}:
        raise ValueError('The cohort must cover all2025months')
    methods = build_method_context(args.knowledge_db, as_of='2025-01-01T00:00:00+00:00', mode='current_method_transfer')
    if len(methods['methods']) != 11:
        raise ValueError('Expected the existing11bounded procedural methods')
    plan = {'version': 1, 'created_at': datetime.now(timezone.utc).isoformat(),
            'data_dir': str(args.data_dir.resolve()), 'knowledge_db': str(args.knowledge_db.resolve()),
            'data_hashes': {name: sha(args.data_dir / name) for name in ('news.json', 'prices_flat.json')},
            'runtime_hashes': runtime_hashes(), 'methods_sha256': digest(methods),
            'profiles': list(PROFILES), 'model': 'gpt-6.1-sol', 'reasoning_effort': 'low',
            'model_temporal_basis': 'User-selected samegpt-6.1-sol model in both arms; chronology constrains supplied news, marketdata and researchhistory, not model pretraining.',
            'model_source': 'https://developers.openai.com/api/docs/models/gpt-6.1-sol',
            'api_budget_usd': 15, 'api_request_limit': 200, 'timeout_seconds': 14400,
            'events': events, 'execution_policy': EXECUTION_POLICY,
            'initial_capital_usd': 100000, 'decision_schedule': 'Each distinct dated news-availability batch, chronologically; first observed batch in each month also reviews all11sectors.',
            'news_count': len(news), 'news_by_month': dict(sorted(Counter(n['published_at'][:7] for n in news).items())),
            'max_followups': 0, 'external_search': False, 'rsi': False,
            'common_news_excerpt_chars': 1000,
            'paired_design': 'Same frozen news, causal price features, model, budget, calendar, execution policy and11methods; isolated histories and accounts. Treatment changes skill procedures and judgment schema together.',
            'limitations': [
                'Retrospectively reconstructed, preselected official-announcement cohort, not comprehensive2025news or an unbiased market-news sample.',
                'Original-page retrieval happens in2026; publication-specific extracts are not contemporaneously captured archives and revisions may remain.',
                'The requestedgpt-6.1-sol model may know historical outcomes; the audit establishes supplied-data chronology, not erasure of pretrained knowledge.',
                'Current abstract methods and2026skills are transferred as procedures only; this is not a claim that the full system existed in2025.',
                'One paired developmental replay, not an independent heldout result, statistical proof or live performance.',
                'No live web search, RSI optimization or outcome-based prompt tuning during this comparison.',
                'Both arms receive identical fixed first1000character excerpts under the existing16-news display cap; the full frozen source records are retained for audit.',
                'Open fills use historical daily opening prices with fixed costs, not executable intraday order-book quotes.',
                'Dividend entitlements without verified payment dates remain unspendable receivables; no reinvestment or cash interest.',
                'Only sector ETFs, no individual-stock selection, leverage or shorting. Portfolio mapping is fixed rather than model-optimized position sizing.'
            ]}
    plan['protocol_sha256'] = digest(plan)
    args.out.mkdir(parents=True, exist_ok=True)
    if (args.out / 'protocol.json').exists():
        raise ValueError('Protocol already exists; use run/report for the existing sealed experiment')
    write_json(args.out / 'methods.json', methods)
    write_json(args.out / 'protocol.json', plan)
    print(json.dumps({'status': 'prepared', 'events_per_profile': len(events), 'news': len(news), 'methods': len(methods['methods']), 'protocol_sha256': plan['protocol_sha256']}), flush=True)


def load_sealed(args):
    plan = read(args.out / 'protocol.json')
    if digest({k: v for k, v in plan.items() if k != 'protocol_sha256'}) != plan['protocol_sha256']:
        raise ValueError('Protocol changed')
    if runtime_hashes() != plan['runtime_hashes']:
        raise ValueError('Runtime changed after protocol freeze; do not silently mix results')
    data_dir = Path(plan['data_dir'])
    for name, expected in plan['data_hashes'].items():
        if sha(data_dir / name) != expected:
            raise ValueError('Frozen data changed')
    methods = read(args.out / 'methods.json')
    if digest(methods) != plan['methods_sha256']:
        raise ValueError('Frozen methods changed')
    validate_method_context(methods, db_path=plan['knowledge_db'])
    return plan, methods, read(data_dir / 'news.json'), read(data_dir / 'prices_flat.json')


def account_context(prices, cycles, as_of):
    from early_winter.sector_backtest import simulate_portfolio
    state = simulate_portfolio(prices, cycles, as_of=as_of)
    return {'as_of': as_of, 'initial_capital': 100000, 'currency': 'USD',
            'cash': state['cash'], 'nav': state['nav'], 'holdings': state['holdings'],
            'execution_policy': EXECUTION_POLICY}


def run(args):
    plan, methods, news, prices = load_sealed(args)
    key = os.environ.get('OPENAI_API_KEY', '').strip()
    if not key:
        raise ValueError('Explicitly authorized process OPENAI_API_KEY required')
    budget = Budget(args.out / 'budget.json', max_usd=15, max_requests=200, timeout_seconds=14400)
    if budget.summary()['unknown_requests']:
        raise ValueError('Unresolved request: preserve budget and inspect; no automatic retry')
    histories = {p: read(args.out / p / 'cycles.json') if (args.out / p / 'cycles.json').exists() else [] for p in PROFILES}
    if any(c['status'] != 'completed' for h in histories.values() for c in h):
        raise ValueError('Failed cycle must be reviewed before a new paid request')
    def event_for(profile, event):
        folder = args.out / profile
        model = SectorModel(key, budget, folder / 'requests', profile=profile, model=plan['model'])
        account = account_context(prices, histories[profile], event['as_of'])
        source_rows = news_at(news, event)
        price_packet = prices_at(prices, event['as_of'])
        write_json(folder / 'inputs' / (event['as_of'][:10] + '.json'),
                   {'as_of': event['as_of'], 'news_ids': sorted(n['id'] for n in source_rows),
                    'news_sha256': digest(source_rows), 'pricing': price_packet, 'portfolio': account})
        with OpportunityStore(folder / 'opportunities.sqlite3') as store:
            result = run_cycle(source_rows, event['as_of'], model, methods, store,
                               pricing=price_packet, max_followups=0, monthly_review=event['monthly_review'],
                               method_validator=lambda c: validate_method_context(c, db_path=plan['knowledge_db']),
                               research_profile=profile, portfolio_context=account)
        return result
    selected = plan['events'][:args.limit] if args.limit else plan['events']
    for index, event in enumerate(selected, 1):
        done = {p: next((c for c in histories[p] if c['as_of'] == event['as_of']), None) for p in PROFILES}
        needed = [p for p in PROFILES if done[p] is None]
        # The production adapter treats every outstanding shared reservation as
        # unresolved. Serialize paid calls so a healthy peer is not mistaken for
        # an interrupted request; both arms still share the same USD15 ledger.
        for profile in needed:
            result = event_for(profile, event)
            histories[profile].append(result)
            write_json(args.out / profile / 'cycles.json', histories[profile])
            done[profile] = result
            if result['status'] != 'completed' or budget.summary()['unknown_requests']:
                raise RuntimeError('Stopped on failed or unresolved cycle; paid retries disabled')
        summary = budget.summary()
        progress = {'event': index, 'event_count': len(plan['events']), 'as_of': event['as_of'],
                    'statuses': {p: done[p]['status'] for p in PROFILES},
                    'directions': {p: dict(Counter(c['direction'] for c in done[p].get('candidates', []))) for p in PROFILES},
                    'budget': summary}
        write_json(args.out / 'progress.json', progress)
        print(json.dumps(progress, ensure_ascii=True), flush=True)
        if any(done[p]['status'] != 'completed' for p in PROFILES) or summary['unknown_requests']:
            raise RuntimeError('Stopped on failed or unresolved cycle; paid retries disabled')
    finalize(args)


def audit_receipts(out):
    violations, inspected, paired = [], 0, {}
    for profile in PROFILES:
        paired[profile] = {}
        for path in sorted((out / profile / 'requests').glob('*.json')):
            receipt = read(path)
            if receipt.get('status') != 'completed':
                violations.append({'profile': profile, 'kind': 'request_not_completed', 'file': path.name})
                continue
            request = receipt['request']
            payload = json.loads(request['input'][1]['content'])
            cutoff = timestamp(payload['as_of'])
            inspected += 1
            for source in payload['sources']:
                if max(timestamp(source['published_at']), timestamp(source['available_at'])) > cutoff:
                    violations.append({'profile': profile, 'kind': 'future_source', 'source_id': source['id']})
            for prior in payload.get('previous_hypotheses', []):
                if timestamp(prior['as_of']) > cutoff:
                    violations.append({'profile': profile, 'kind': 'future_hypothesis'})
            for prior in payload.get('matured_reviews', []):
                if timestamp(prior['observed_at']) > cutoff:
                    violations.append({'profile': profile, 'kind': 'future_review'})
            if len(request['tools']) != 1 or request['tools'][0]['name'] != 'submit_sector_research':
                violations.append({'profile': profile, 'kind': 'unexpected_external_tool'})
            paired[profile][payload['as_of']] = digest(payload['sources'])
    common = sorted(set(paired['baseline']) & set(paired['skills_v1']))
    for moment in common:
        if paired['baseline'][moment] != paired['skills_v1'][moment]:
            violations.append({'kind': 'paired_model_visible_sources_differ', 'as_of': moment})
    return {'requests_inspected': inspected, 'paired_dates': len(common),
            'violations': violations, 'passed': not violations,
            'scope': 'Request timestamps/source equality/tool exposure only. Does not prove semantic correctness or eliminate pretrained knowledge.'}


def finalize(args):
    from early_winter.sector_backtest import simulate_portfolio, buy_and_hold_benchmark
    plan, methods, news, prices = load_sealed(args)
    profiles = {}
    for profile in PROFILES:
        path = args.out / profile / 'cycles.json'
        cycles = read(path) if path.exists() else []
        portfolio = simulate_portfolio(prices, cycles)
        candidates = [c for cycle in cycles for c in cycle.get('candidates', [])]
        profiles[profile] = {'cycles': len(cycles), 'completed_cycles': sum(c['status'] == 'completed' for c in cycles),
                             'directions': dict(Counter(c['direction'] for c in candidates)),
                             'fundamental_directions': dict(Counter(c.get('fundamental_direction', 'not_recorded') for c in candidates)),
                             'gate_reasons': dict(Counter(g for c in candidates for g in c.get('gate_reasons', []))),
                             'portfolio': portfolio}
        write_json(args.out / profile / 'portfolio.json', portfolio)
    benchmark = buy_and_hold_benchmark(prices, 'SPY')
    audit = audit_receipts(args.out)
    budget = Budget(args.out / 'budget.json', max_usd=15, max_requests=200, timeout_seconds=14400).summary() if (args.out / 'budget.json').exists() else None
    result = {'protocol': plan, 'status': 'completed' if all(p['completed_cycles'] == len(plan['events']) for p in profiles.values()) and audit['passed'] else 'incomplete',
              'profiles': profiles, 'benchmark': benchmark, 'temporal_audit': audit, 'budget': budget}
    write_json(args.out / 'comparison.json', result)
    print(json.dumps({'status': result['status'], 'profiles': {p: {'cycles': v['completed_cycles'], 'directions': v['directions'], 'nav': v['portfolio']['nav']} for p, v in profiles.items()}, 'audit': audit, 'budget': budget}, ensure_ascii=True), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('prepare', 'run', 'report'))
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--knowledge-db', type=Path, default=ROOT / 'memory_training/private/knowledge.db')
    parser.add_argument('--limit', type=int, help='Run only a chronological prefix, retaining the same sealed protocol and budget.')
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be positive')
    {'prepare': prepare, 'run': run, 'report': finalize}[args.command](args)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # Never echo provider exceptions or credentials. Durable receipts hold
        # structured redacted diagnostics for inspection.
        print(json.dumps({'status': 'stopped', 'error_type': type(error).__name__, 'notice': 'Inspect retained structured receipts. No automatic API retry.'}), flush=True)
        raise SystemExit(1)
