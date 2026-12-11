"""Causal input tests for the paired replay, independent of model output."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
spec = importlib.util.spec_from_file_location('skill_replay', ROOT / 'scripts/run_sector_skill_backtest.py')
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


def bar(day, close, split=1):
    return {'date': day, 'open': close, 'high': close, 'low': close, 'close': close,
            'volume': 1000, 'dividend': 0, 'split': split,
            'open_at': day + 'T14:30:00+00:00', 'close_at': day + 'T21:00:00+00:00'}


class ReplayTimeTests(unittest.TestCase):
    def test_future_prices_and_actions_cannot_change_past_model_context(self):
        rows = [bar('2024-12-02', 100), bar('2025-01-03', 110), bar('2025-12-05', 50, 2)]
        prices = {ticker: deepcopy(rows) for ticker in replay.SECTORS.values()}
        original = replay.prices_at(prices, '2025-01-03T23:00:00+00:00')
        for values in prices.values():
            values[-1].update(close=99999, split=99, dividend=999)
        self.assertEqual(original, replay.prices_at(prices, '2025-01-03T23:00:00+00:00'))
        value = json.loads(original['energy']['text'])
        self.assertEqual(value['prior_calendar_day_price_returns_pct']['30'], 10)
        self.assertNotIn('2025-12', json.dumps(original))

    def test_only_known_splits_correct_trailing_returns(self):
        rows = [bar('2025-10-01', 100), bar('2025-12-05', 50, 2)]
        prices = {ticker: deepcopy(rows) for ticker in replay.SECTORS.values()}
        value = json.loads(replay.prices_at(prices, '2025-12-05T23:00:00+00:00')['energy']['text'])
        self.assertEqual(value['prior_calendar_day_price_returns_pct']['30'], 0)

    def test_unclosed_bar_is_unavailable(self):
        prices = {ticker: [bar('2025-01-02', 100), bar('2025-01-03', 200)] for ticker in replay.SECTORS.values()}
        packet = replay.prices_at(prices, '2025-01-03T18:00:00+00:00')
        self.assertEqual(json.loads(packet['energy']['text'])['last_session'], '2025-01-02')

    def test_news_publication_and_availability_both_gate_access(self):
        news = [
            {'id': 'known', 'published_at': '2025-01-01T12:00:00Z', 'available_at': '2025-01-02T05:00:00Z', 'text': 'known'},
            {'id': 'not_arrived', 'published_at': '2025-01-01T12:00:00Z', 'available_at': '2025-01-04T05:00:00Z', 'text': 'future'},
            {'id': 'not_published', 'published_at': '2025-01-04T12:00:00Z', 'available_at': '2025-01-02T05:00:00Z', 'text': 'future'}]
        event = {'as_of': '2025-01-03T23:00:00Z', 'trigger_ids': ['known']}
        self.assertEqual([x['id'] for x in replay.news_at(news, event)], ['known'])
        self.assertTrue(replay.news_at(news, event)[0]['is_trigger'])

    def test_common_excerpt_bound_is_independent_of_arm_history(self):
        item = {'id': 'N', 'published_at': '2025-01-01T00:00:00Z', 'available_at': '2025-01-02T00:00:00Z', 'text': 'a' * 2000}
        out = replay.news_at([item], {'as_of': '2025-01-03T23:00:00Z', 'trigger_ids': ['N']})[0]
        self.assertEqual(len(out['text']), 1000)
        self.assertEqual(out['provenance']['full_frozen_text_chars'], 2000)
        self.assertEqual(len(item['text']), 2000)

    def test_event_schedule_does_not_depend_on_outcomes(self):
        news = [{'id': 'N1', 'published_at': '2025-01-01T12:00:00Z', 'available_at': '2025-01-02T05:00:00Z'}]
        events = replay.build_events(news)
        changed = deepcopy(news)
        changed[0]['future_return'] = 999
        self.assertEqual(events, replay.build_events(changed))
        self.assertEqual(len([x for x in events if x['monthly_review']]), 1)
        self.assertEqual(events[0]['as_of'], '2025-01-02T05:00:00+00:00')
        self.assertEqual(len(events), 1)


if __name__ == '__main__':
    unittest.main()
