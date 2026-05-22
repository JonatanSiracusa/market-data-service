"""
Script de arranque del Market Data Service.

Uso:
    python scripts/start.py [--host 0.0.0.0] [--port 8001] [--log-level INFO]

Variables de entorno (alternativa a los flags):
    MDS_HOST, MDS_PORT, MDS_LOG_LEVEL, MDS_CACHE_SIZE,
    MDS_INITIAL_BARS, MDS_WS_QUEUE, MDS_FILL_GAPS,
    MDS_CLOCK_INTERVAL, MDS_STALE_SECS

Ejemplo produccion:
    MDS_PORT=8001 MDS_LOG_LEVEL=INFO python scripts/start.py

Ejemplo desarrollo con CSV replay:
    MDS_LOG_LEVEL=DEBUG python scripts/start.py
"""

import argparse
import os
import sys
from pathlib import Path

# Agregamos el directorio raiz del proyecto al path.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Market Data Service v1',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument('--host',      default='0.0.0.0', help='Host de escucha')
    parser.add_argument('--port',      type=int, default=8001, help='Puerto')
    parser.add_argument('--log-level', default='INFO',
                        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
                        help='Nivel de logging')
    parser.add_argument('--reload',    action='store_true',
                        help='Modo hot-reload (solo desarrollo)')
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    # Seteamos variables de entorno desde los args
    # (solo si no estan ya seteadas).
    os.environ.setdefault('MDS_HOST',      args.host)
    os.environ.setdefault('MDS_PORT',      str(args.port))
    os.environ.setdefault('MDS_LOG_LEVEL', args.log_level)

    import uvicorn
    uvicorn.run(
        'src.api.main:app',
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level.lower(),
    )


if __name__ == '__main__':
    main()

