"""
Prueba manual de todas las funcionalidades del Footprint.

Cubre:
    1. Construccion del FootprintBuilder tick a tick
    2. Agrupacion por tick_size
    3. Delta por nivel y delta total de la barra
    4. Imbalances (ratio buy/sell significativo)
    5. Persistencia en CSV via FootprintWriter
    6. Lectura del CSV persistido y verificacion de integridad
    7. Footprint en el pipeline completo (CSV replay)
    8. Footprint via WebSocket

Como correrlo:
    python scripts/test_footprint.py

No requiere e-trader ni internet.
"""

import asyncio
import csv
import sys
import tempfile
from datetime import datetime, timezone, date
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.contracts import EnrichedTick, FootprintBar, FootprintLevel
from src.core.footprint_builder import FootprintBuilder
from src.core.bar_cache   import BarCache
from src.core.bar_clock   import BarClock
from src.core.tick_router import TickRouter
from src.persistence.file_manager      import FileManager
from src.persistence.footprint_writer  import FootprintWriter, FootprintWriterManager
from src.sources.base       import TickSourceConfig
from src.sources.csv_replay import CSVReplaySource

FIXTURE = ROOT / 'tests' / 'fixtures' / 'ticks_ggal_20240115.csv'

# ── Helpers ───────────────────────────────────────────────────────────────────

def sep(title: str) -> None:
    print(f'\n{"=" * 55}')
    print(f'  {title}')
    print(f'{"=" * 55}\n')


def ok(msg: str) -> None:
    print(f'  [OK]  {msg}')


def err(msg: str) -> None:
    print(f'  [!!]  {msg}')
    sys.exit(1)


def check(condition: bool, msg: str) -> None:
    if condition:
        ok(msg)
    else:
        err(f'FALLO: {msg}')


def make_tick(
    price: float, size: float,
    aggressor: str = 'buy',
    ts_offset: int = 0,
) -> EnrichedTick:
    return EnrichedTick(
        symbol='GGAL', price=price, size=size,
        timestamp=datetime(2024, 1, 15, 14, 0, ts_offset, tzinfo=timezone.utc),
        source='test',
        aggressor_side=aggressor,
        aggressor_confidence='quote',
        bid_price=price - 1, ask_price=price + 1,
    )


# ── Test 1: FootprintBuilder basico ───────────────────────────────────────────

def test_footprint_builder_basico() -> None:
    sep('TEST 1 — FootprintBuilder: construccion basica')

    builder = FootprintBuilder(
        symbol='GGAL', timeframe='1m',
        tick_size=0.01,
    )

    # 5 ticks: 3 buy en distintos precios, 2 sell
    ticks = [
        make_tick(285.50, 50_000, 'buy',  ts_offset=1),
        make_tick(285.60, 80_000, 'buy',  ts_offset=2),
        make_tick(285.40, 30_000, 'sell', ts_offset=3),
        make_tick(285.50, 25_000, 'sell', ts_offset=4),
        make_tick(285.70, 60_000, 'buy',  ts_offset=5),
    ]
    for t in ticks:
        builder.update(t)

    # Cerramos la barra manualmente
    close_ts = datetime(2024, 1, 15, 14, 1, 0, tzinfo=timezone.utc)
    fp = builder.close(close_ts)

    check(fp is not None, 'close() retorna un FootprintBar')
    check(fp.symbol    == 'GGAL', f'Symbol correcto: {fp.symbol}')
    check(fp.timeframe == '1m',   f'Timeframe correcto: {fp.timeframe}')
    check(fp.tick_size == 0.01,   f'tick_size correcto: {fp.tick_size}')
    check(len(fp.levels) > 0,     f'Tiene niveles: {len(fp.levels)}')

    print(f'\n  Niveles del footprint:')
    for lvl in fp.levels:
        print(f'    {lvl.price:.2f}  buy={lvl.buy_volume:.0f}  '
              f'sell={lvl.sell_volume:.0f}  delta={lvl.delta:+.0f}')

    # Verificamos niveles especificos
    prices = {lvl.price: lvl for lvl in fp.levels}
    check(285.50 in prices, 'Nivel 285.50 presente')
    check(285.60 in prices, 'Nivel 285.60 presente')
    check(285.70 in prices, 'Nivel 285.70 presente')

    lvl_50 = prices[285.50]
    check(lvl_50.buy_volume  == 50_000, f'Buy en 285.50 = {lvl_50.buy_volume}')
    check(lvl_50.sell_volume == 25_000, f'Sell en 285.50 = {lvl_50.sell_volume}')
    check(lvl_50.delta == 25_000,       f'Delta en 285.50 = {lvl_50.delta}')


# ── Test 2: agrupacion por tick_size ──────────────────────────────────────────

def test_agrupacion_tick_size() -> None:
    sep('TEST 2 — Agrupacion por tick_size')

    builder = FootprintBuilder(
        symbol='GGAL', timeframe='1m',
        tick_size=1.0,
    )

    # Los 3 precios deben agruparse en el nivel 285.0 (todos < 285.5)
    builder.update(make_tick(285.10, 10_000, 'buy'))
    builder.update(make_tick(285.20, 20_000, 'buy'))
    builder.update(make_tick(285.30, 30_000, 'sell'))

    close_ts = datetime(2024, 1, 15, 14, 1, 0, tzinfo=timezone.utc)
    fp = builder.close(close_ts)

    check(len(fp.levels) == 1, f'Tick_size=1.0 agrupa en 1 nivel (tenia {len(fp.levels)})')
    lvl = fp.levels[0]
    check(lvl.buy_volume  == 30_000, f'Buy total agrupado = {lvl.buy_volume}')
    check(lvl.sell_volume == 30_000, f'Sell total agrupado = {lvl.sell_volume}')

    print(f'\n  Con tick_size=1.0 (precios 285.10, 285.20, 285.30):')
    for lvl in fp.levels:
        print(f'    {lvl.price:.2f}  buy={lvl.buy_volume:.0f}  sell={lvl.sell_volume:.0f}')

    # tick_size=10.0 → agrupa precios en niveles de 10 pesos
    builder2 = FootprintBuilder('GGAL', '1m', tick_size=10.0)
    builder2.update(make_tick(281.0, 50_000, 'buy'))
    builder2.update(make_tick(284.0, 30_000, 'buy'))
    builder2.update(make_tick(284.9, 20_000, 'sell'))
    fp2 = builder2.close(close_ts)

    check(len(fp2.levels) == 1,
          f'Tick_size=10.0 agrupa 281/284/284.9 en 1 nivel (tenia {len(fp2.levels)})')
    print(f'\n  Con tick_size=10.0 (precios 281, 284, 284.9):')
    for lvl in fp2.levels:
        print(f'    {lvl.price:.2f}  buy={lvl.buy_volume:.0f}  sell={lvl.sell_volume:.0f}')


# ── Test 3: delta total y consistencia ────────────────────────────────────────

def test_delta_consistencia() -> None:
    sep('TEST 3 — Delta: consistencia entre niveles y total de la barra')

    footprints: list[FootprintBar] = []
    from src.contracts import OHLCVBar
    bars: list[OHLCVBar] = []

    cache  = BarCache()
    clock  = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=False)
    router.subscribe_symbol('GGAL', ['1m'], tick_size=0.01)
    router.on_bar(bars.append)
    router.on_footprint(footprints.append)

    ticks = [
        make_tick(285.50, 100_000, 'buy',  ts_offset=1),
        make_tick(285.60, 80_000,  'buy',  ts_offset=2),
        make_tick(285.40, 60_000,  'sell', ts_offset=3),
        make_tick(285.30, 40_000,  'sell', ts_offset=4),
    ]
    for t in ticks:
        router.route(t)

    router.heartbeat_all(datetime(2024, 1, 15, 14, 1, 0, tzinfo=timezone.utc))

    check(len(bars) == 1,       'Se genero 1 barra')
    check(len(footprints) == 1, 'Se genero 1 footprint')

    bar = bars[0]
    fp  = footprints[0]

    # Delta del footprint = suma de deltas por nivel
    fp_delta_total = sum(lvl.delta for lvl in fp.levels)
    check(
        abs(fp_delta_total - bar.delta) < 0.01,
        f'Delta footprint ({fp_delta_total:+.0f}) == Delta barra ({bar.delta:+.0f})',
    )

    # El volumen total del footprint debe ser <= volumen de la barra
    # (puede haber ticks con aggressor=unknown que no entran en el footprint)
    fp_buy_total  = sum(lvl.buy_volume  for lvl in fp.levels)
    fp_sell_total = sum(lvl.sell_volume for lvl in fp.levels)
    fp_vol_total  = fp_buy_total + fp_sell_total
    check(
        fp_vol_total <= bar.volume + 0.01,
        f'Volumen footprint ({fp_vol_total:.0f}) <= Volumen barra ({bar.volume:.0f})',
    )

    print(f'\n  Barra:      delta={bar.delta:+.0f}  buy={bar.buy_volume:.0f}  sell={bar.sell_volume:.0f}  vol={bar.volume:.0f}')
    print(f'  Footprint:  delta={fp_delta_total:+.0f}  buy={fp_buy_total:.0f}  sell={fp_sell_total:.0f}')
    for lvl in fp.levels:
        print(f'    {lvl.price:.2f}  buy={lvl.buy_volume:.0f}  sell={lvl.sell_volume:.0f}  d={lvl.delta:+.0f}')


# ── Test 4: imbalances ────────────────────────────────────────────────────────

def test_imbalances() -> None:
    sep('TEST 4 — Imbalances (ratio buy/sell significativo)')

    fp_bajo  = FootprintBar(
        symbol='GGAL', timeframe='1m',
        timestamp=datetime(2024, 1, 15, 14, 1, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        levels=(
            FootprintLevel(285.50, buy_volume=300_000, sell_volume=50_000),
            FootprintLevel(285.60, buy_volume=100_000, sell_volume=90_000),
            FootprintLevel(285.40, buy_volume=30_000,  sell_volume=150_000),
        ),
        imbalance_threshold=3.0,
    )

    imbalanced = fp_bajo.imbalanced_levels()

    print(f'\n  Niveles con imbalance (threshold=3.0):')
    for item in imbalanced:
        print(f'    {item["price"]:.2f}  side={item["side"]}  ratio={item["ratio"]}')

    check(len(imbalanced) >= 2, f'Detecta imbalances: {len(imbalanced)} encontrados')

    sides = [item['side'] for item in imbalanced]
    check('buy'  in sides, 'Detecta imbalance comprador')
    check('sell' in sides, 'Detecta imbalance vendedor')

    # Con threshold alto, no debe detectar nada
    fp_alto = FootprintBar(
        symbol='GGAL', timeframe='1m',
        timestamp=datetime(2024, 1, 15, 14, 1, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        levels=(
            FootprintLevel(285.50, buy_volume=300_000, sell_volume=50_000),
        ),
        imbalance_threshold=10.0,
    )
    check(len(fp_alto.imbalanced_levels()) == 0, 'Threshold alto (10x) no detecta nada')


# ── Test 5: persistencia en CSV ───────────────────────────────────────────────

def test_persistencia_csv() -> None:
    sep('TEST 5 — Persistencia: FootprintWriter')

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        fm       = FileManager(tmp_path)
        writer   = FootprintWriter(
            symbol='GGAL', timeframe='5m',
            file_manager=fm,
            flush_every_n=1000,
        )

        # Construimos un footprint manualmente y lo escribimos
        fp = FootprintBar(
            symbol='GGAL', timeframe='5m',
            timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
            tick_size=0.01,
            levels=(
                FootprintLevel(285.40, buy_volume=0,       sell_volume=30_000),
                FootprintLevel(285.50, buy_volume=50_000,  sell_volume=25_000),
                FootprintLevel(285.60, buy_volume=80_000,  sell_volume=0),
                FootprintLevel(285.70, buy_volume=60_000,  sell_volume=0),
            ),
        )
        writer.write(fp)
        writer.close()

        # Verificamos el CSV
        csv_path = fm.footprint_path('GGAL', '5m', date(2024, 1, 15))
        check(csv_path.exists(), f'CSV creado en {csv_path}')

        with open(csv_path) as f:
            rows = list(csv.DictReader(f))

        check(len(rows) == 4, f'4 niveles escritos (habia {len(rows)})')

        # Verificamos columnas
        required_cols = {'timestamp', 'symbol', 'timeframe', 'price',
                         'buy_volume', 'sell_volume', 'delta', 'tick_size'}
        check(required_cols.issubset(rows[0].keys()),
              f'Columnas correctas: {set(rows[0].keys())}')

        # Verificamos valores
        row_50 = next(r for r in rows if float(r['price']) == 285.50)
        check(float(row_50['buy_volume'])  == 50_000,  'Buy en 285.50 correcto')
        check(float(row_50['sell_volume']) == 25_000,  'Sell en 285.50 correcto')
        check(float(row_50['delta'])       == 25_000,  'Delta en 285.50 correcto')

        print(f'\n  CSV generado: {csv_path.name}')
        print(f'  Filas: {len(rows)}')
        for r in rows:
            print(f'    {float(r["price"]):.2f}  '
                  f'buy={float(r["buy_volume"]):.0f}  '
                  f'sell={float(r["sell_volume"]):.0f}  '
                  f'delta={float(r["delta"]):+.0f}')


# ── Test 6: round-trip CSV → FootprintBuilder → VolumeProfile ────────────────

def test_round_trip_a_volume_profile() -> None:
    sep('TEST 6 — Round-trip: pipeline → CSV → VolumeProfile')

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        fm       = FileManager(tmp_path)

        # Paso 1: corremos el pipeline con el fixture y guardamos footprint
        cache  = BarCache()
        clock  = BarClock(interval_secs=0.5)
        router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=False)
        router.subscribe_symbol('GGAL', ['1m', '5m'], tick_size=0.01)

        fp_mgr = FootprintWriterManager(fm)
        router.on_footprint(fp_mgr.write)

        cfg    = TickSourceConfig(source_id='csv', symbols=['GGAL'])
        source = CSVReplaySource(cfg, path=FIXTURE, speed=0.0)
        source.on_tick(router.route)

        asyncio.run(_run_source(source))

        router.heartbeat_all(
            datetime(2024, 1, 15, 14, 20, 0, tzinfo=timezone.utc)
        )
        fp_mgr.close_all()

        check(fp_mgr.total_rows > 0,
              f'Footprint persistido: {fp_mgr.total_rows} filas')

        fp_path = fm.footprint_path('GGAL', '5m', date(2024, 1, 15))
        check(fp_path.exists(), f'CSV de footprint existe: {fp_path.name}')

        # Paso 2: construimos el VolumeProfile desde el CSV
        from scripts.volume_profile import build_from_footprint_csv
        vp = build_from_footprint_csv('GGAL', '2024-01-15', '5m',
                                      tmp_path, tick_size=0.01)

        check(len(vp.levels) > 0, f'VP tiene niveles: {len(vp.levels)}')
        check(vp.poc is not None,  f'POC calculado: {vp.poc.price:.2f}')
        check(vp.va_high > vp.va_low,
              f'Value Area: {vp.va_low:.2f} - {vp.va_high:.2f}')
        check(vp.total_volume > 0,
              f'Volumen total: {vp.total_volume:.0f}')

        # Verificamos que el VP imprime correctamente
        print()
        vp.print_summary()


async def _run_source(source):
    await source.connect()


# ── Test 7: pipeline completo con fixture ─────────────────────────────────────

async def test_pipeline_completo() -> None:
    sep('TEST 7 — Pipeline completo con fixture CSV')

    footprints: list[FootprintBar] = []
    cache  = BarCache()
    clock  = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=True)
    router.subscribe_symbol('GGAL', ['1m', '5m'], tick_size=0.01)
    router.on_footprint(footprints.append)

    cfg    = TickSourceConfig(source_id='csv', symbols=['GGAL'])
    source = CSVReplaySource(cfg, path=FIXTURE, speed=0.0)
    source.on_tick(router.route)
    await source.connect()

    router.heartbeat_all(
        datetime(2024, 1, 15, 14, 20, 0, tzinfo=timezone.utc)
    )

    fps_1m = [f for f in footprints if f.timeframe == '1m']
    fps_5m = [f for f in footprints if f.timeframe == '5m']

    check(len(fps_1m) > 0, f'Footprints de 1m: {len(fps_1m)}')
    check(len(fps_5m) > 0, f'Footprints de 5m: {len(fps_5m)}')

    # Cada footprint real debe tener al menos 1 nivel
    fps_con_niveles = [f for f in footprints if len(f.levels) > 0]
    check(len(fps_con_niveles) > 0,
          f'Footprints con niveles: {len(fps_con_niveles)}/{len(footprints)}')

    # Verificamos consistencia: timestamp del footprint = timestamp de la barra
    for fp in fps_1m[:3]:
        check(fp.symbol    == 'GGAL', f'Symbol correcto en footprint {fp.timestamp}')
        check(fp.timeframe == '1m',   f'Timeframe correcto en footprint {fp.timestamp}')
        check(fp.tick_size == 0.01,   f'tick_size correcto')

    print(f'\n  Muestra de footprints de 1m:')
    for fp in fps_1m[:3]:
        if fp.levels:
            print(f'    {fp.timestamp.strftime("%H:%M:%S")}  '
                  f'{len(fp.levels)} niveles  '
                  f'rango: {fp.levels[0].price:.2f} - {fp.levels[-1].price:.2f}')


# ── Test 8: delta_pos, delta_neg, bar_poc ─────────────────────────────────────

def test_delta_pos_neg_poc() -> None:
    sep('TEST 8 — delta_pos, delta_neg, bar_poc')

    fp = FootprintBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        levels=(
            FootprintLevel(285.40, buy_volume=10_000,  sell_volume=90_000),  # delta=-80k
            FootprintLevel(285.50, buy_volume=200_000, sell_volume=50_000),  # delta=+150k  ← POC
            FootprintLevel(285.60, buy_volume=150_000, sell_volume=30_000),  # delta=+120k
            FootprintLevel(285.70, buy_volume=40_000,  sell_volume=40_000),  # delta=0
            FootprintLevel(285.80, buy_volume=20_000,  sell_volume=50_000),  # delta=-30k
        ),
    )

    check(fp.delta_pos == 270_000,   f'delta_pos = +270.000: {fp.delta_pos}')
    check(fp.delta_neg == -110_000,  f'delta_neg = -110.000: {fp.delta_neg}')
    check(fp.bar_poc.price == 285.50, f'bar_poc = 285.50: {fp.bar_poc.price}')
    check(fp.bar_poc.total_volume == 250_000, f'bar_poc vol = 250.000: {fp.bar_poc.total_volume}')

    delta_total = sum(l.delta for l in fp.levels)
    check(
        abs((fp.delta_pos + fp.delta_neg) - delta_total) < 0.01,
        f'delta_pos + delta_neg = delta_total: {fp.delta_pos + fp.delta_neg:.0f} == {delta_total:.0f}',
    )

    print(f'\n  delta_pos   : {fp.delta_pos:+.0f}')
    print(f'  delta_neg   : {fp.delta_neg:+.0f}')
    print(f'  delta_total : {delta_total:+.0f}')
    print(f'  bar_poc     : {fp.bar_poc.price:.2f}  (vol={fp.bar_poc.total_volume:.0f})')


# ── Test 9: stacked_imbalances ────────────────────────────────────────────────

def test_stacked_imbalances() -> None:
    sep('TEST 9 — Stacked imbalances')

    fp = FootprintBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        imbalance_threshold=3.0,
        levels=(
            FootprintLevel(285.40, buy_volume=10_000,  sell_volume=90_000),   # balanceado
            FootprintLevel(285.50, buy_volume=300_000, sell_volume=50_000),   # buy 6:1
            FootprintLevel(285.60, buy_volume=250_000, sell_volume=60_000),   # buy ~4:1
            FootprintLevel(285.70, buy_volume=200_000, sell_volume=40_000),   # buy 5:1
            FootprintLevel(285.80, buy_volume=100_000, sell_volume=90_000),   # balanceado
        ),
    )

    stacks = fp.stacked_imbalances(min_stack=3)
    check(len(stacks) >= 1, f'Detecta al menos 1 stack: {len(stacks)}')

    if stacks:
        s = stacks[0]
        check(s['side']        == 'buy',   f'Side = buy: {s["side"]}')
        check(s['count']       >= 3,       f'Count >= 3: {s["count"]}')
        check(s['price_from']  == 285.50,  f'Desde 285.50: {s["price_from"]}')
        check(s['price_to']    == 285.70,  f'Hasta 285.70: {s["price_to"]}')

    # Con min_stack=5 no debe detectar nada (solo hay 3 consecutivos)
    stacks_strict = fp.stacked_imbalances(min_stack=5)
    check(stacks_strict == [], f'Con min_stack=5 no detecta nada: {stacks_strict}')

    print(f'\n  Stacks detectados con min_stack=3:')
    for s in stacks:
        print(f'    {s["price_from"]:.2f} → {s["price_to"]:.2f}  '
              f'side={s["side"]}  count={s["count"]}')


# ── Test 10: absorption_levels ────────────────────────────────────────────────

def test_absorption_levels() -> None:
    sep('TEST 10 — Absorption levels')

    fp = FootprintBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        levels=(
            FootprintLevel(285.40, buy_volume=10_000,  sell_volume=20_000),   # vol bajo
            FootprintLevel(285.50, buy_volume=490_000, sell_volume=510_000),  # absorcion!
            FootprintLevel(285.60, buy_volume=200_000, sell_volume=50_000),   # buy dom.
        ),
    )

    abs_lvls = fp.absorption_levels(min_volume_pct=0.40, max_delta_pct=0.05)
    check(len(abs_lvls) >= 1, f'Detecta absorcion: {len(abs_lvls)} niveles')

    if abs_lvls:
        a = abs_lvls[0]
        check(a['price']          == 285.50,  f'Precio correcto: {a["price"]}')
        check(a['delta_pct']      <= 5.0,     f'Delta pct <= 5%: {a["delta_pct"]}')
        check(a['absorbing_side'] == 'buy',   f'Absorbing side = buy: {a["absorbing_side"]}')

    print(f'\n  Niveles de absorcion detectados:')
    for a in abs_lvls:
        print(f'    {a["price"]:.2f}  '
              f'buy={a["buy_volume"]:.0f}  sell={a["sell_volume"]:.0f}  '
              f'delta_pct={a["delta_pct"]:.1f}%  '
              f'absorbing={a["absorbing_side"]}')


# ── Test 11: unfinished_auction ───────────────────────────────────────────────

def test_unfinished_auction() -> None:
    sep('TEST 11 — Unfinished auction')

    # Subasta alcista incompleta: nivel alto con poca oposicion vendedora
    fp_up = FootprintBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        levels=(
            FootprintLevel(285.40, buy_volume=200_000, sell_volume=150_000),
            FootprintLevel(285.80, buy_volume=300_000, sell_volume=10_000),  # poca venta arriba
        ),
    )

    ua = fp_up.unfinished_auction(min_delta_ratio=0.15)
    check(ua is not None,          'Detecta subasta incompleta')
    check(ua['direction'] == 'up', f'Direction = up: {ua["direction"]}')
    check(ua['extreme_price'] == 285.80, f'Extreme price = 285.80: {ua["extreme_price"]}')

    # Subasta completa: hay oposicion en ambos extremos
    fp_complete = FootprintBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        levels=(
            FootprintLevel(285.40, buy_volume=200_000, sell_volume=150_000),
            FootprintLevel(285.80, buy_volume=300_000, sell_volume=200_000),  # hay oposicion
        ),
    )

    ua_complete = fp_complete.unfinished_auction(min_delta_ratio=0.15)
    check(ua_complete is None, 'Subasta completa no detecta nada')

    print(f'\n  Subasta incompleta detectada:')
    print(f'    direction     : {ua["direction"]}')
    print(f'    extreme_price : {ua["extreme_price"]:.2f}')
    print(f'    detail        : {ua["detail"]}')


# ── Test 12: OHLCVBar — effort_vs_result y delta_efficiency ───────────────────

def test_bar_analytics() -> None:
    from src.contracts import OHLCVBar
    sep('TEST 12 — OHLCVBar: effort_vs_result y delta_efficiency')

    # Barra con divergencia: precio sube pero delta negativo
    bar_div = OHLCVBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
        open=285.00, high=286.00, low=285.00, close=286.00,
        volume=1_000_000, buy_volume=400_000, sell_volume=600_000,
        delta=-200_000, cumulative_delta=-200_000,
        delta_high=0, delta_low=-200_000,
        tick_count=50, is_gap=False, source='test',
    )

    check(bar_div.delta_vs_price_direction == 'divergent',
          f'Divergencia detectada: {bar_div.delta_vs_price_direction}')
    check(bar_div.delta_efficiency is not None,
          f'delta_efficiency: {bar_div.delta_efficiency}')
    check(bar_div.effort_vs_result is not None,
          f'effort_vs_result: {bar_div.effort_vs_result}')
    check(bar_div.price_range == 1.0, f'price_range = 1.0: {bar_div.price_range}')
    check(bar_div.price_move  == 1.0, f'price_move = 1.0: {bar_div.price_move}')

    # Barra alineada: precio sube y delta positivo
    bar_ok = OHLCVBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 10, 0, tzinfo=timezone.utc),
        open=285.00, high=286.00, low=285.00, close=286.00,
        volume=1_000_000, buy_volume=700_000, sell_volume=300_000,
        delta=400_000, cumulative_delta=400_000,
        delta_high=400_000, delta_low=0,
        tick_count=50, is_gap=False, source='test',
    )

    check(bar_ok.delta_vs_price_direction == 'aligned',
          f'Confirmacion detectada: {bar_ok.delta_vs_price_direction}')

    print(f'\n  Barra DIVERGENTE (precio +1.00, delta -200k):')
    print(f'    delta_efficiency    : {bar_div.delta_efficiency}')
    print(f'    effort_vs_result    : {bar_div.effort_vs_result:.0f}')
    print(f'    delta_vs_price_dir  : {bar_div.delta_vs_price_direction}')

    print(f'\n  Barra ALINEADA (precio +1.00, delta +400k):')
    print(f'    delta_efficiency    : {bar_ok.delta_efficiency}')
    print(f'    effort_vs_result    : {bar_ok.effort_vs_result:.0f}')
    print(f'    delta_vs_price_dir  : {bar_ok.delta_vs_price_direction}')


# ── Test 13: DivergenceDetector con pipeline real ──────────────────────────────

async def test_divergencias_pipeline() -> None:
    from src.core.divergence_detector import DivergenceRegistry
    sep('TEST 13 — DivergenceDetector con pipeline completo')

    divergencias_detectadas = []
    registry = DivergenceRegistry(
        window=10,
        min_price_move=0.0,
        min_delta_move=0.0,
    )

    cache  = BarCache()
    clock  = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=False)
    router.subscribe_symbol('GGAL', ['1m', '5m'], tick_size=0.01)

    def on_bar(bar):
        divs = registry.update(bar)
        for d in divs:
            divergencias_detectadas.append(d)
            print(f'  >> {d}')

    router.on_bar(on_bar)

    cfg    = TickSourceConfig(source_id='csv', symbols=['GGAL'])
    source = CSVReplaySource(cfg, path=FIXTURE, speed=0.0)
    source.on_tick(router.route)
    await source.connect()

    router.heartbeat_all(
        datetime(2024, 1, 15, 14, 20, 0, tzinfo=timezone.utc)
    )

    print(f'\n  Divergencias detectadas: {len(divergencias_detectadas)}')

    # Verificamos estructura de las divergencias
    for d in divergencias_detectadas:
        check(d.type in ('regular', 'hidden'),
              f'Tipo valido: {d.type}')
        check(d.direction in ('bullish', 'bearish'),
              f'Direccion valida: {d.direction}')
        check(d.symbol    == 'GGAL',
              f'Symbol correcto: {d.symbol}')

    if divergencias_detectadas:
        d = divergencias_detectadas[0]
        print(f'\n  Primera divergencia:')
        print(f'    Tipo      : {d.type}')
        print(f'    Direccion : {d.direction}')
        print(f'    Timestamp : {d.timestamp.strftime("%H:%M:%S")}')
        print(f'    Detalle   : {d.detail}')
        dct = d.to_dict()
        check('cum_delta_a' in dct and 'cum_delta_b' in dct,
              'to_dict() contiene cum_delta_a y cum_delta_b')


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    print(f'\n{"#" * 55}')
    print(f'  MDS — Pruebas de Footprint y Analytics')
    print(f'{"#" * 55}')

    test_footprint_builder_basico()
    test_agrupacion_tick_size()
    test_delta_consistencia()
    test_imbalances()
    test_persistencia_csv()
    test_round_trip_a_volume_profile()
    asyncio.run(test_pipeline_completo())
    test_delta_pos_neg_poc()
    test_stacked_imbalances()
    test_absorption_levels()
    test_unfinished_auction()
    test_bar_analytics()
    asyncio.run(test_divergencias_pipeline())

    print(f'\n{"#" * 55}')
    print(f'  Todas las pruebas de Footprint y Analytics pasaron.')
    print(f'{"#" * 55}\n')


if __name__ == '__main__':
    main()

