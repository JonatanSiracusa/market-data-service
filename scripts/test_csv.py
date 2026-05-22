"""
Prueba manual: CSVReplaySource → pipeline completo → barras en consola.

Corre el pipeline con el fixture de ticks y muestra las barras
que se generan en tiempo real. No requiere conexion a internet
ni a e-trader.

Como correrlo (desde la raiz del proyecto):
    python scripts/test_csv.py

Salida esperada:
    Barras de 1m y 5m con OHLCV + order flow, impresas en consola.
"""

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.contracts import OHLCVBar, FootprintBar
from src.core.bar_cache  import BarCache
from src.core.bar_clock  import BarClock
from src.core.tick_router import TickRouter
from src.sources.base    import TickSourceConfig
from src.sources.csv_replay import CSVReplaySource

# ── Configuracion ─────────────────────────────────────────────────────────────

CSV_PATH   = ROOT / 'tests' / 'fixtures' / 'ticks_ggal_20240115.csv'
SYMBOL     = 'GGAL'
TIMEFRAMES = ['1m', '5m']
TICK_SIZE  = 0.01


# ── Callbacks de salida ───────────────────────────────────────────────────────

def on_bar(bar: OHLCVBar) -> None:
    tag  = '[GAP]' if bar.is_gap else '     '
    side = ''
    if bar.volume > 0:
        buy_pct  = bar.buy_volume  / bar.volume * 100
        sell_pct = bar.sell_volume / bar.volume * 100
        side = f'  buy={buy_pct:.0f}%  sell={sell_pct:.0f}%  delta={bar.delta:+.0f}'

    print(
        f'{tag} [{bar.timeframe:3s}] {bar.timestamp.strftime("%H:%M:%S")}  '
        f'O={bar.open:.2f}  H={bar.high:.2f}  L={bar.low:.2f}  C={bar.close:.2f}  '
        f'vol={bar.volume:.0f}  ticks={bar.tick_count}'
        f'{side}'
    )


def on_footprint(fb: FootprintBar) -> None:
    print(f'      [FP {fb.timeframe}] {fb.timestamp.strftime("%H:%M:%S")}  '
          f'{len(fb.levels)} niveles  tick_size={fb.tick_size}')
    for lvl in fb.levels[:3]:   # mostramos los 3 primeros niveles
        print(f'        precio={lvl.price:.2f}  '
              f'buy={lvl.buy_volume:.0f}  sell={lvl.sell_volume:.0f}  '
              f'delta={lvl.delta:+.0f}')


# ── Pipeline ──────────────────────────────────────────────────────────────────

async def main() -> None:
    print(f'\n{"=" * 60}')
    print(f'  MDS — Prueba CSV Replay')
    print(f'  Archivo: {CSV_PATH.name}')
    print(f'  Simbolo: {SYMBOL}  Timeframes: {TIMEFRAMES}')
    print(f'{"=" * 60}\n')

    cache  = BarCache(max_bars=500)
    clock  = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=True)

    router.subscribe_symbol(SYMBOL, TIMEFRAMES, tick_size=TICK_SIZE)
    router.on_bar(on_bar)
    router.on_footprint(on_footprint)

    cfg    = TickSourceConfig(source_id='csv', symbols=[SYMBOL])
    source = CSVReplaySource(cfg, path=CSV_PATH, speed=0.0)
    source.on_tick(router.route)

    print('Procesando ticks...\n')
    await source.connect()

    # Cerramos la ultima barra activa.
    router.heartbeat_all(
        datetime(2024, 1, 15, 14, 20, 0, tzinfo=timezone.utc)
    )

    # Resumen del cache.
    print(f'\n{"=" * 60}')
    print('  RESUMEN DEL CACHE')
    print(f'{"=" * 60}')
    for tf in TIMEFRAMES:
        bars = cache.last_n(SYMBOL, tf, 10)
        print(f'\n  {SYMBOL}/{tf}: {len(bars)} barras en cache')
        if bars:
            last = bars[-1]
            print(f'    Ultima barra: ts={last.timestamp.strftime("%H:%M:%S")}  '
                  f'close={last.close:.2f}  vol={last.volume:.0f}  '
                  f'delta={last.delta:+.0f}  cum_delta={last.cumulative_delta:+.0f}')

    print('\n  Prueba CSV completada.\n')


if __name__ == '__main__':
    asyncio.run(main())
