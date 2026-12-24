"""VEXORA analytical core entry point."""
from __future__ import annotations

import argparse
import os


def main() -> None:
    parser = argparse.ArgumentParser(description='VEXORA — Data. Value. Insight.')
    parser.add_argument('--host', default=os.getenv('VEXORA_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=os.getenv('VEXORA_PORT', '8765'))
    parser.add_argument('--demo', action='store_true', help='Use explicitly isolated test/demo data')
    args = parser.parse_args()
    if args.demo:
        os.environ['VEXORA_DEMO'] = '1'
    if args.host not in ('127.0.0.1', 'localhost', '::1') and not os.getenv('VEXORA_API_TOKEN'):
        parser.error('A non-loopback host requires VEXORA_API_TOKEN.')
    import uvicorn
    uvicorn.run('vexora.app:app', host=args.host, port=args.port, log_level='info')


if __name__ == '__main__':
    main()
