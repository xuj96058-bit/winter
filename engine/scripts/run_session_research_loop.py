"""Run offline research with Codex-session responses supplied by an operator.

This command queues requests; it cannot access subscription credentials or start
Codex itself. A supervising Codex task supplies each schema-conforming response.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'vendor/ndxbots/src')]
from memory_training.session_research_client import SessionResearchClient
from memory_training.research_client import ResearchClientError
from memory_training.candidate_evaluator import CandidateEvaluator
from memory_training.research_loop import run_loop


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--events', type=Path, default=ROOT / 'research_history/memory-events-v1/events.json')
    parser.add_argument('--arms', nargs='+', choices=['no_memory', 'raw', 'distilled'], default=['distilled'])
    parser.add_argument('--rounds', type=int, choices=range(1, 4), default=2)
    parser.add_argument('--candidates-per-round', type=int, choices=range(1, 4), default=1)
    parser.add_argument('--memory-limit', type=int, choices=range(1, 4), default=1)
    parser.add_argument('--candidate-mode', choices=['parameters', 'factor_strategy'], default='parameters',
                        help='Generate factor formulas and combinations, or retain five-parameter research')
    parser.add_argument('--max-calls', type=int, default=4)
    parser.add_argument('--response-timeout', type=float, default=900)
    args = parser.parse_args()
    config = {key: getattr(args, key) for key in
              ('arms', 'rounds', 'candidates_per_round', 'memory_limit', 'max_calls', 'response_timeout')}
    config.update(provider='codex_session', model='codex/current-session', billing_source='current Codex session')
    client_options = {}
    if args.candidate_mode == 'factor_strategy':
        config.update(candidate_mode=args.candidate_mode, max_input_chars=131072)
        client_options['max_input_chars'] = config['max_input_chars']
    output = args.output.resolve()
    client = SessionResearchClient(output, max_calls=args.max_calls, timeout_seconds=args.response_timeout, **client_options)
    evaluator = CandidateEvaluator(ROOT, output / 'evaluations')
    try:
        state = run_loop(ROOT, output, args.events.resolve(), config, client, evaluator)
    except ResearchClientError as error:
        print(json.dumps({'status': 'stopped', 'error_type': type(error).__name__,
                          'model_activity': client.summary()}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps({'status': state['status'], 'report': str(output / 'report.html'),
                      'model_activity': state['api_summary']}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print('Session research stopped: ' + type(error).__name__ + '. Inspect the local research state.', file=sys.stderr)
        raise SystemExit(1)
