"""
Prueba manual: YFinanceSource → warm-up del cache → barras en consola.

Descarga barras historicas de GGAL.BA desde yfinance y las carga
en el BarCache. Requiere conexion a internet.

Como correrlo (desde la raiz del proyecto):
    pip install yfinance
    python scripts/test_yfinance.py

Salida esperada:
    Barras diarias e intradiarias de GGAL con OHLCV.
"""

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.core.bar_cache import BarCache
from src.sources.base   import TickSourceConfig
from src.sources.yfinance_source import YFinanceSource

# ── Configuracion ─────────────────────────────────────────────────────────────

SYMBOLS     = ['GGAL', 'YPFD']
TIMEFRAMES  = ['1d', '1h', '30m', '5m']
N_BARS      = 20                          # barras a descargar por simbolo/tf
SYMBOL_SUFFIX = '.BA'                     # sufijo MERV en yfinance


# ── Pipeline ──────────────────────────────────────────────────────────────────

async def main() -> None:
    print(f'\n{"=" * 60}')
    print(f'  MDS — Prueba YFinance')
    print(f'  Simbolos: {SYMBOLS}')
    print(f'  Timeframes: {TIMEFRAMES}')
    print(f'  N barras: {N_BARS}')
    print(f'{"=" * 60}\n')

    cache  = BarCache(max_bars=500)
    config = TickSourceConfig(source_id='yfinance', symbols=SYMBOLS)
    source = YFinanceSource(
        config,
        symbol_suffix=SYMBOL_SUFFIX,
        request_delay_s=0.5,
    )

    await source.connect()

    # ── Warm-up del cache ─────────────────────────────────────────────────────
    print('Iniciando warm-up del cache...\n')

    await source.warm_up_cache(
        cache=cache,
        symbols=SYMBOLS,
        timeframes=TIMEFRAMES,
        n_bars=N_BARS,
    )

    # ── Mostrar resultados ────────────────────────────────────────────────────
    print(f'\n{"=" * 60}')
    print('  BARRAS EN CACHE')
    print(f'{"=" * 60}')

    total = 0
    for sym in SYMBOLS:
        for tf in TIMEFRAMES:
            bars = cache.last_n(sym, tf, N_BARS)
            if not bars:
                print(f'\n  {sym}/{tf}: sin datos')
                continue

            total += len(bars)
            print(f'\n  {sym}/{tf}: {len(bars)} barras')
            print(f'  {"timestamp":20s}  {"open":>8s}  {"high":>8s}  '
                  f'{"low":>8s}  {"close":>8s}  {"volume":>12s}')
            print(f'  {"-"*70}')
            for bar in bars[-5:]:   # mostramos las ultimas 5
                print(
                    f'  {bar.timestamp.strftime("%Y-%m-%d %H:%M:%S"):20s}  '
                    f'{bar.open:8.2f}  {bar.high:8.2f}  '
                    f'{bar.low:8.2f}  {bar.close:8.2f}  '
                    f'{bar.volume:12.0f}'
                )

    print(f'\n  Total barras cargadas en cache: {total}')

    # ── Prueba fetch individual ───────────────────────────────────────────────
    print(f'\n{"=" * 60}')
    print('  FETCH INDIVIDUAL (GGAL 1d, ultimos 10 dias)')
    print(f'{"=" * 60}\n')

    start = datetime.now(tz=timezone.utc) - timedelta(days=14)
    bars  = await source.fetch_bars('GGAL', '1d', start)

    if bars:
        print(f'  {len(bars)} barras descargadas')
        last = bars[-1]
        print(f'  Ultima: {last.timestamp.date()}  '
              f'O={last.open:.2f}  H={last.high:.2f}  '
              f'L={last.low:.2f}  C={last.close:.2f}  '
              f'vol={last.volume:.0f}')
    else:
        print('  Sin datos — verificar conexion a internet y sufijo del simbolo.')

    # ── Verificacion MultiIndex ───────────────────────────────────────────────
    print(f'\n{"=" * 60}')
    print('  VERIFICACION FORMATO DATAFRAME')
    print(f'{"=" * 60}\n')

    try:
        import yfinance as yf
        import pandas as pd

        df = yf.download('GGAL.BA', period='5d', interval='1d',
                         progress=False, auto_adjust=True)
        print(f'  Tipo de columnas: {type(df.columns).__name__}')
        print(f'  Columnas: {list(df.columns)}')
        if isinstance(df.columns, pd.MultiIndex):
            print('  [!] MultiIndex detectado — _flatten_columns activo')
        else:
            print('  Columnas simples — sin necesidad de flatten')
        print(f'  Shape: {df.shape}')
        print(f'  Ultima fila:')
        if not df.empty:
            print(f'    {df.iloc[-1].to_dict()}')
    except Exception as e:
        print(f'  Error al verificar DataFrame: {e}')

    print('\n  Prueba yfinance completada.\n')


if __name__ == '__main__':
    asyncio.run(main())
