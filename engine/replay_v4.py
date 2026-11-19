"""Replay the frozen v0.4 selections and two benchmarks without parameter search."""
from contextlib import ExitStack
from datetime import datetime
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'vendor/ndxbots/src')]

import pandas as pd

from early_winter.half_centered_policy import build_shadow_observations
from early_winter.policies import FixedPolicy
from early_winter.runner import load_configuration, load_inputs, sha256, verify_inputs, write_json
from early_winter.training import BootstrapThenPolicy
from early_winter.training_runner import checked_simulate, csv
from early_winter.training_v3 import load_risk_free, score_period
from early_winter.training_v4 import RouterV4, candidates_v4
from ndxbots.backtest.intraday import IntradaySimulator
from ndxbots.backtest.intraday_prices import IntradayPriceStore


def replay(output):
    frozen = ROOT / 'runs/stage4-diagnosed-20261025'
    summary = json.loads((frozen / 'summary.json').read_text(encoding='utf-8'))
    protocol = json.loads((frozen / 'protocol.json').read_text(encoding='utf-8'))
    if sha256(frozen / 'protocol.json') != summary['protocol_sha256']:
        raise ValueError('Frozen protocol changed')
    if sha256(ROOT / 'src/early_winter/scoring_v3.py') != summary['scoring_sha256']:
        raise ValueError('Frozen scoring implementation changed')
    if candidates_v4() != protocol['candidates']:
        raise ValueError('Frozen candidate definitions changed')
    verify_inputs(ROOT / 'data')
    _, settings = load_configuration(ROOT, ROOT / 'config/agent.json')
    frames, market, _ = load_inputs(ROOT, settings)
    baseline = pd.read_csv(frozen / 'baseline/curve.csv', parse_dates=['date'],
                           float_precision='round_trip')
    observations = build_shadow_observations(market, baseline)
    dates = market.loc[settings.bt_start:settings.bt_end].index
    rates, _ = load_risk_free(ROOT / 'research_inputs/DGS3MO.csv', dates)
    policies = {
        'primary': RouterV4(observations, summary['folds'],
                            summary['selections']['primary'], candidates_v4()),
        'fixed_half': BootstrapThenPolicy(summary['folds'][0]['train_end'], FixedPolicy(.5)),
        'baseline': None,
    }
    store = IntradayPriceStore(settings.intraday_root)
    rows = []
    for name, policy in policies.items():
        print('REPLAY ' + name, flush=True)
        simulator = IntradaySimulator(settings, *frames, minute_store=store)
        result = checked_simulate(simulator, settings, policy)
        expected = pd.read_csv(frozen / name / 'curve.csv', float_precision='round_trip')
        actual = result['curve'].reset_index(drop=True)
        pd.testing.assert_series_equal(pd.to_datetime(actual.date), pd.to_datetime(expected.date))
        fields = ['equity', 'cash', 'gross_exp']
        pd.testing.assert_frame_equal(actual[fields], expected[fields],
                                      check_exact=False, rtol=1e-12, atol=1e-8)
        target = output / name
        target.mkdir()
        for table in ('curve', 'decisions', 'fills', 'holdings', 'completion'):
            csv(target / (table + '.csv'), result[table])
        write_json(target / 'audit.json', result['audit'])
        metrics = score_period(result, summary['validation_start'], summary['validation_end'],
                               settings.initial_cash, rates, summary['scoring'])
        write_json(target / 'metrics.json', metrics)
        rows.append({'case': name, 'historical_account_path_reproduced': True,
                     **{key: metrics[key] for key in
                        ('total_return', 'sharpe', 'max_drawdown', 'max_underwater_sessions')}})
    verify_inputs(ROOT / 'data')
    report = {'passed': True, 'version': '0.4', 'parameter_search_performed': False,
              'new_unseen_evaluation': False, 'scoring': summary['scoring'],
              'validation_start': summary['validation_start'],
              'validation_end': summary['validation_end'], 'comparison': rows,
              'note': 'Frozen historical replay; scores are not renormalized into a new three-case cohort.'}
    write_json(output / 'replay_verification.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    output = (args.output or ROOT / 'runs' / f'v4-replay-{datetime.now():%Y%m%d-%H%M%S-%f}').resolve()
    if output.exists():
        parser.error('Output directory already exists')
    output.mkdir(parents=True)
    try:
        with ExitStack() as stack:
            for name in ('socket.socket.connect', 'socket.create_connection'):
                stack.enter_context(patch(name, side_effect=RuntimeError('Replay is offline')))
            report = replay(output)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as error:
        write_json(output / 'failure.json', {'type': type(error).__name__, 'message': str(error)})
        raise


if __name__ == '__main__':
    raise SystemExit(main())
