"""
Prueba manual de todas las funcionalidades del Volume Profile.

Cubre:
    1. Construccion desde footprint CSV (metodo preciso)
    2. Construccion desde barras OHLCV (metodo aproximado)
    3. POC correcto (nivel con mayor volumen)
    4. Value Area: el 70% del volumen desde el POC
    5. HVN: High Volume Nodes
    6. LVN: Low Volume Nodes
    7. Construccion multi-dia (perfil semanal)
    8. Impresion en consola (histograma)
    9. Guardado de imagen PNG (si matplotlib esta instalado)

Como correrlo:
    python scripts/test_volume_profile.py
    python scripts/test_volume_profile.py --plot   (genera imagen)

No requiere e-trader ni internet.
Requiere haber corrido primero:
    python scripts/test_footprint.py   (genera datos de prueba)
O tener datos en data/ de ruedas reales.
"""

import argparse
import asyncio
import sys
import tempfile
from datetime import datetime, date, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.contracts import OHLCVBar, FootprintBar, FootprintLevel
from src.core.bar_cache   import BarCache
from src.core.bar_clock   import BarClock
from src.core.tick_router import TickRouter
from src.persistence.file_manager      import FileManager
from src.persistence.bar_writer        import BarWriterManager
from src.persistence.footprint_writer  import FootprintWriterManager
from src.sources.base       import TickSourceConfig
from src.sources.csv_replay import CSVReplaySource
from scripts.volume_profile import (
    VolumeProfile, VolumeProfileLevel,
    build_from_footprint_csv,
    build_from_bars_csv,
    build_multi_day,
    plot_profile,
)

FIXTURE = ROOT / 'tests' / 'fixtures' / 'ticks_ggal_20240115.csv'


# ── Helpers ───────────────────────────────────────────────────────────────────

def sep(title: str) -> None:
    print(f'\n{"=" * 55}')
    print(f'  {title}')
    print(f'{"=" * 55}\n')


def ok(msg: str) -> None:
    print(f'  [OK]  {msg}')


def err(msg: str) -> None:
    print(f'  [!!]  FALLO: {msg}')
    sys.exit(1)


def check(condition: bool, msg: str) -> None:
    if condition:
        ok(msg)
    else:
        err(msg)


def make_vp_manual() -> tuple[VolumeProfile, Path]:
    """
    Construye un VolumeProfile de prueba con datos conocidos,
    guarda el footprint CSV en un directorio temporal, y retorna
    (vp, tmp_path) para que los tests puedan reusar los archivos.
    """
    tmp   = tempfile.mkdtemp()
    tmp_p = Path(tmp)
    fm    = FileManager(tmp_p)

    # Footprint con distribucion conocida:
    #   285.40: 10k buy, 90k sell  → sell dominante
    #   285.50: 200k buy, 50k sell → buy dominante (POC)
    #   285.60: 150k buy, 30k sell → buy dominante
    #   285.70: 40k buy, 40k sell  → balanceado
    #   285.80: 20k buy, 10k sell  → buy leve

    writer = FootprintWriterManager(fm)
    fp = FootprintBar(
        symbol='GGAL', timeframe='5m',
        timestamp=datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc),
        tick_size=0.01,
        levels=(
            FootprintLevel(285.40, buy_volume=10_000,  sell_volume=90_000),
            FootprintLevel(285.50, buy_volume=200_000, sell_volume=50_000),
            FootprintLevel(285.60, buy_volume=150_000, sell_volume=30_000),
            FootprintLevel(285.70, buy_volume=40_000,  sell_volume=40_000),
            FootprintLevel(285.80, buy_volume=20_000,  sell_volume=10_000),
        ),
    )
    writer.write(fp)
    writer.close_all()

    vp = build_from_footprint_csv('GGAL', '2024-01-15', '5m', tmp_p)
    return vp, tmp_p


# ── Test 1: POC ───────────────────────────────────────────────────────────────

def test_poc() -> None:
    sep('TEST 1 — POC (Point of Control)')

    vp, _ = make_vp_manual()

    check(vp.poc is not None, 'POC calculado')

    # El POC debe ser el nivel con mayor volumen total
    # 285.50: 200k + 50k = 250k  ← mayor
    # 285.60: 150k + 30k = 180k
    check(vp.poc.price == 285.50,
          f'POC en 285.50 (nivel con mayor volumen): {vp.poc.price}')
    check(vp.poc.volume == 250_000,
          f'Volumen del POC = 250.000: {vp.poc.volume}')

    print(f'\n  POC: {vp.poc.price:.2f}  vol={vp.poc.volume:.0f}  '
          f'buy={vp.poc.buy_volume:.0f}  sell={vp.poc.sell_volume:.0f}')

    # Volumenes totales
    total_esperado = (10+90+200+50+150+30+40+40+20+10) * 1000
    check(abs(vp.total_volume - total_esperado) < 1,
          f'Volumen total correcto: {vp.total_volume:.0f}')


# ── Test 2: Value Area ────────────────────────────────────────────────────────

def test_value_area() -> None:
    sep('TEST 2 — Value Area (70% del volumen)')

    vp, _ = make_vp_manual()

    check(vp.va_high > 0,          f'VA High calculado: {vp.va_high:.2f}')
    check(vp.va_low  > 0,          f'VA Low calculado:  {vp.va_low:.2f}')
    check(vp.va_high >= vp.poc.price, 'VA High >= POC')
    check(vp.va_low  <= vp.poc.price, 'VA Low  <= POC')
    check(vp.va_high >  vp.va_low,    'VA High > VA Low')

    # El VA debe contener al menos el 70% del volumen
    va_vol = sum(
        lvl.volume for lvl in vp.levels
        if vp.va_low <= lvl.price <= vp.va_high
    )
    va_pct = va_vol / vp.total_volume * 100
    check(va_pct >= 69.9,
          f'Value Area contiene >= 70% del volumen: {va_pct:.1f}%')

    print(f'\n  VA Low : {vp.va_low:.2f}')
    print(f'  POC    : {vp.poc.price:.2f}')
    print(f'  VA High: {vp.va_high:.2f}')
    print(f'  % volumen en VA: {va_pct:.1f}%')


# ── Test 3: HVN y LVN ────────────────────────────────────────────────────────

def test_hvn_lvn() -> None:
    sep('TEST 3 — HVN y LVN')

    vp, _ = make_vp_manual()

    hvns = vp.hvn(threshold_pct=1.5)
    lvns = vp.lvn(threshold_pct=0.5)

    print(f'  Total de niveles: {len(vp.levels)}')
    print(f'  Volumen promedio: {vp.total_volume / len(vp.levels):.0f}')

    check(len(hvns) > 0, f'HVN detectados: {len(hvns)}')
    check(len(lvns) > 0, f'LVN detectados: {len(lvns)}')

    # El POC debe estar entre los HVN
    poc_en_hvn = any(abs(h.price - vp.poc.price) < 0.001 for h in hvns)
    check(poc_en_hvn, f'El POC ({vp.poc.price}) esta en los HVN')

    print(f'\n  HVN ({len(hvns)} niveles):')
    for h in sorted(hvns, key=lambda x: x.volume, reverse=True):
        print(f'    {h.price:.2f}  vol={h.volume:.0f}')

    print(f'\n  LVN ({len(lvns)} niveles):')
    for l in sorted(lvns, key=lambda x: x.price):
        print(f'    {l.price:.2f}  vol={l.volume:.0f}')


# ── Test 4: construccion desde barras OHLCV ───────────────────────────────────

def test_desde_barras() -> None:
    sep('TEST 4 — Construccion desde barras OHLCV (metodo aproximado)')

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        fm    = FileManager(tmp_p)

        # Generamos barras desde el fixture
        cache  = BarCache()
        clock  = BarClock(interval_secs=0.5)
        router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=False)
        router.subscribe_symbol('GGAL', ['5m'], tick_size=0.01)

        bw = BarWriterManager(fm)
        router.on_bar(bw.write)

        cfg    = TickSourceConfig(source_id='csv', symbols=['GGAL'])
        source = CSVReplaySource(cfg, path=FIXTURE, speed=0.0)
        source.on_tick(router.route)
        asyncio.run(source.connect())
        router.heartbeat_all(
            datetime(2024, 1, 15, 14, 20, 0, tzinfo=timezone.utc)
        )
        bw.close_all()

        bar_path = fm.bar_path('GGAL', '5m', date(2024, 1, 15))
        check(bar_path.exists(), f'CSV de barras existe: {bar_path.name}')

        vp = build_from_bars_csv('GGAL', '2024-01-15', '5m', tmp_p)

        check(len(vp.levels) > 0,  f'VP desde barras tiene niveles: {len(vp.levels)}')
        check(vp.poc is not None,   f'POC calculado: {vp.poc.price:.2f}')
        check(vp.va_high > vp.va_low, 'Value Area calculada correctamente')

        print(f'\n  VP desde barras:')
        print(f'    Niveles : {len(vp.levels)}')
        print(f'    POC     : {vp.poc.price:.2f}')
        print(f'    VA Low  : {vp.va_low:.2f}')
        print(f'    VA High : {vp.va_high:.2f}')
        print(f'    Vol total: {vp.total_volume:.0f}')


# ── Test 5: multi-dia ─────────────────────────────────────────────────────────

def test_multi_dia() -> None:
    sep('TEST 5 — Volume Profile multi-dia')

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        fm    = FileManager(tmp_p)

        # Creamos footprints para dos "dias" (mismo fixture, distinta fecha)
        def write_fp_for_date(d: str, price_offset: float) -> None:
            writer = FootprintWriterManager(fm)
            fp = FootprintBar(
                symbol='GGAL', timeframe='5m',
                timestamp=datetime.fromisoformat(f'{d}T14:05:00+00:00'),
                tick_size=0.01,
                levels=(
                    FootprintLevel(285.50 + price_offset, 100_000, 30_000),
                    FootprintLevel(285.60 + price_offset, 200_000, 50_000),
                    FootprintLevel(285.70 + price_offset, 80_000,  20_000),
                ),
            )
            writer.write(fp)
            writer.close_all()

        write_fp_for_date('2024-01-15', 0.0)
        write_fp_for_date('2024-01-16', 0.5)

        # VP de un solo dia
        vp_1d = build_from_footprint_csv('GGAL', '2024-01-15', '5m', tmp_p)

        # VP multi-dia
        vp_2d = build_multi_day('GGAL', ['2024-01-15', '2024-01-16'],
                                 '5m', tmp_p)

        check(
            vp_2d.total_volume > vp_1d.total_volume,
            f'VP multi-dia tiene mas volumen: {vp_2d.total_volume:.0f} > {vp_1d.total_volume:.0f}',
        )
        check(
            abs(vp_2d.total_volume - vp_1d.total_volume * 2) < 1,
            f'Volumen multi-dia = suma de los dias individuales',
        )
        check(vp_2d.poc is not None, f'POC del multi-dia: {vp_2d.poc.price:.2f}')

        print(f'\n  VP 1 dia  : niveles={len(vp_1d.levels)}  vol={vp_1d.total_volume:.0f}  POC={vp_1d.poc.price:.2f}')
        print(f'  VP 2 dias : niveles={len(vp_2d.levels)}  vol={vp_2d.total_volume:.0f}  POC={vp_2d.poc.price:.2f}')


# ── Test 6: impresion en consola ──────────────────────────────────────────────

def test_impresion_consola() -> None:
    sep('TEST 6 — Impresion en consola (histograma)')

    vp, _ = make_vp_manual()

    print('  Resumen:')
    vp.print_summary()

    print('\n  Perfil completo:')
    vp.print_profile(max_bar_width=30)

    ok('Impresion en consola completada sin errores')


# ── Test 7: imagen PNG (opcional) ─────────────────────────────────────────────

def test_imagen_png(save: bool) -> None:
    sep('TEST 7 — Guardado de imagen PNG')

    try:
        import matplotlib
        matplotlib.use('Agg')   # sin ventana, solo archivo
    except ImportError:
        print('  [SKIP] matplotlib no instalado — omitiendo test de imagen')
        print('         Instalar con: pip install matplotlib')
        return

    vp, _ = make_vp_manual()

    with tempfile.TemporaryDirectory() as tmp:
        png_path = Path(tmp) / 'vp_test.png'
        plot_profile(vp, save_path=png_path)

        check(png_path.exists(), f'PNG creado: {png_path.name}')
        check(png_path.stat().st_size > 0, 'PNG no esta vacio')

        print(f'\n  Imagen guardada: {png_path}')
        print(f'  Tamaño: {png_path.stat().st_size / 1024:.1f} KB')

        if save:
            import shutil
            dest = ROOT / 'vp_test.png'
            shutil.copy(png_path, dest)
            print(f'\n  Copiada a: {dest}')
            print(f'  Abrir para verificar visualmente.')


# ── Test 8: VP desde datos reales del fixture ─────────────────────────────────

async def test_con_fixture_real() -> None:
    sep('TEST 8 — VP completo desde fixture real')

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        fm    = FileManager(tmp_p)

        # Pipeline completo
        cache  = BarCache()
        clock  = BarClock(interval_secs=0.5)
        router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=False)
        router.subscribe_symbol('GGAL', ['5m'], tick_size=0.01)

        fp_mgr = FootprintWriterManager(fm)
        bw_mgr = BarWriterManager(fm)
        router.on_footprint(fp_mgr.write)
        router.on_bar(bw_mgr.write)

        cfg    = TickSourceConfig(source_id='csv', symbols=['GGAL'])
        source = CSVReplaySource(cfg, path=FIXTURE, speed=0.0)
        source.on_tick(router.route)
        await source.connect()

        router.heartbeat_all(
            datetime(2024, 1, 15, 14, 20, 0, tzinfo=timezone.utc)
        )
        fp_mgr.close_all()
        bw_mgr.close_all()

        # VP desde footprint
        vp_fp = build_from_footprint_csv('GGAL', '2024-01-15', '5m', tmp_p)
        # VP desde barras
        vp_bars = build_from_bars_csv('GGAL', '2024-01-15', '5m', tmp_p)

        check(vp_fp.poc is not None,   f'POC desde footprint: {vp_fp.poc.price:.2f}')
        check(vp_bars.poc is not None, f'POC desde barras:    {vp_bars.poc.price:.2f}')

        # El POC de ambos metodos debe estar cerca (no identico por la aproximacion)
        diff = abs(vp_fp.poc.price - vp_bars.poc.price)
        print(f'\n  Diferencia de POC entre metodos: {diff:.2f}')
        print(f'  (esperado: pequeño — ambos deben apuntar a zona de alto volumen)')

        print(f'\n  Desde footprint:')
        vp_fp.print_summary()

        print(f'\n  Desde barras (aproximacion):')
        vp_bars.print_summary()


# ── Main ──────────────────────────────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument('--plot', action='store_true',
                   help='Guarda imagen PNG del VP en el directorio actual')
    return p.parse_args()


def main() -> None:
    args = parse_args()

    print(f'\n{"#" * 55}')
    print(f'  MDS — Pruebas de Volume Profile')
    print(f'{"#" * 55}')

    test_poc()
    test_value_area()
    test_hvn_lvn()
    test_desde_barras()
    test_multi_dia()
    test_impresion_consola()
    test_imagen_png(save=args.plot)
    asyncio.run(test_con_fixture_real())

    print(f'\n{"#" * 55}')
    print(f'  Todas las pruebas de Volume Profile pasaron.')
    print(f'{"#" * 55}\n')


if __name__ == '__main__':
    main()
    
