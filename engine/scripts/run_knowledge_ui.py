"""Launch the local knowledge and drawdown workbench."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))

from memory_training.knowledge_server import KnowledgeApplication, create_server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=ROOT / 'memory_training/private/knowledge.db',
                        help='Managed local knowledge DB; use this same path with the memory CLI')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error('port must be between 0 and 65535')
    app = KnowledgeApplication(ROOT, args.db.resolve())
    with create_server(app, args.port) as server:
        print(f'Early Winter knowledge workbench: http://127.0.0.1:{server.server_address[1]}', flush=True)
        print('Local SQLite storage. Ctrl+C to stop.', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
