"""Run a bounded, retrospective memory/proposal/backtest experiment."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'vendor/ndxbots/src')]
from memory_training.research_client import ResearchClient, ResearchClientError
from memory_training.candidate_evaluator import CandidateEvaluator
from memory_training.research_loop import run_loop


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='Persistent run directory; same arguments resume safely')
    parser.add_argument('--events', type=Path, default=ROOT / 'research_history/memory-events-v1/events.json')
    parser.add_argument('--model', required=True, help='Explicit OpenRouter model ID')
    parser.add_argument('--arms', nargs='+', choices=['no_memory', 'raw', 'distilled'], default=['distilled'])
    parser.add_argument('--rounds', type=int, default=1)
    parser.add_argument('--candidates-per-round', type=int, default=1)
    parser.add_argument('--memory-limit', type=int, default=1)
    parser.add_argument('--candidate-mode', choices=['parameters', 'factor_strategy'], default='parameters',
                        help='Generate factor formulas and combinations, or retain five-parameter research')
    parser.add_argument('--max-calls', type=int, default=12)
    parser.add_argument('--max-cost-usd', type=float, default=.50)
    parser.add_argument('--max-output-tokens', type=int, default=2048)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    config = {k: getattr(args, k) for k in ('model', 'arms', 'rounds', 'candidates_per_round', 'memory_limit', 'max_calls', 'max_cost_usd', 'max_output_tokens')}
    client_options = {}
    if args.candidate_mode == 'factor_strategy':
        config.update(candidate_mode=args.candidate_mode, max_input_chars=131072)
        client_options['max_input_chars'] = config['max_input_chars']
    client = ResearchClient(output / 'api_ledger.db', model=args.model, max_calls=args.max_calls,
                            max_cost_usd=args.max_cost_usd, max_output_tokens=args.max_output_tokens, **client_options)
    evaluator = CandidateEvaluator(ROOT, output / 'evaluations')
    try:
        result = run_loop(ROOT, output, args.events.resolve(), config, client, evaluator)
    except ResearchClientError as error:
        # Only fixed classifications and allowlisted counters leave the client.
        # Never print arbitrary exception text or remote response bodies.
        print(json.dumps({'status': 'stopped', 'error_type': type(error).__name__,
                          'api': client.summary()}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps({'status': result['status'], 'report': str(output / 'report.html'), 'api': result['api_summary']}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        # Exception bodies can originate remotely. The durable report records type only.
        print('Research loop stopped: ' + type(error).__name__ + '. Inspect research_state.json and API ledger status.', file=sys.stderr)
        raise SystemExit(1)
