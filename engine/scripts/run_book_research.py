"""Explicit, bounded book-guided candlestick research using an existing API key."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from early_winter.workbench.chat import ChatError
from early_winter.workbench.providers import PROVIDERS, provider_environment_key
from memory_training.book_research import run_book_research
from memory_training.knowledge_store import KnowledgeStore


def main(argv=None):
    parser = argparse.ArgumentParser(description='書籍蒸餾、獨立蠟燭圖策略、回測與回饋；不部署交易。')
    parser.add_argument('--source-id', required=True)
    parser.add_argument('--db', type=Path, default=ROOT / 'memory_training/private/knowledge.db')
    parser.add_argument('--provider', choices=PROVIDERS, default='openai')
    parser.add_argument('--model', default='gpt-6.1-sol')
    parser.add_argument('--memory-ids', type=int, nargs='+')
    parser.add_argument('--max-calls', type=int, default=12)
    parser.add_argument('--max-cost-usd', type=float, default=None,
                        help='Optional conservative local estimate cap; currently configured for GPT-6.1 Sol only.')
    parser.add_argument('--initial-candidates', type=int, default=3)
    parser.add_argument('--rounds', type=int, default=2)
    args = parser.parse_args(argv)
    key = provider_environment_key(args.provider)
    if not key:
        parser.error('所選服務商尚未提供環境憑證；亦可在本機工作台的 AI 連線輸入後執行。')
    cap = args.max_cost_usd
    if cap is None and args.provider == 'openai' and args.model == 'gpt-6.1-sol':
        cap = 2.0
    try:
        result = run_book_research(KnowledgeStore(args.db), ROOT, args.source_id,
            provider_id=args.provider, model=args.model, api_key=key, memory_ids=args.memory_ids,
            max_calls=args.max_calls, max_estimated_cost_usd=cap,
            initial_candidates=args.initial_candidates, rounds=args.rounds,
            progress=lambda value: print(value, flush=True))
    except (ValueError, OSError, ChatError):
        print('研究未啟動或資料驗證失敗，請檢查來源、模型和本機資料。', file=sys.stderr)
        return 1
    print(json.dumps({key: result.get(key) for key in ('run_id','status','error','api_summary')}, ensure_ascii=False))
    return 0 if result['status'] == 'complete' else 1


if __name__ == '__main__':
    raise SystemExit(main())
