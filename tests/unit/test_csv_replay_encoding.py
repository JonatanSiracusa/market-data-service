"""Tests para CSVReplaySource: encoding BOM, columnas, parseo."""
import csv
from pathlib import Path
import pytest
from src.sources.base import TickSourceConfig
from src.sources.csv_replay import CSVReplaySource

BASE_ROWS = [
    {'timestamp': '2026-05-15T14:01:00+00:00', 'symbol': 'GGAL', 'price': '285.50', 'size': '50000'},
    {'timestamp': '2026-05-15T14:01:01+00:00', 'symbol': 'GGAL', 'price': '285.60', 'size': '30000'},
]
FULL_COLS = ['timestamp','symbol','price','size','bid_price','bid_size','ask_price','ask_size','aggressor_side','aggressor_confidence','source','conditions','irregular']

def write_csv(path, rows, columns, bom=False):
    enc = 'utf-8-sig' if bom else 'utf-8'
    with open(path, 'w', newline='', encoding=enc) as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        w.writeheader()
        for row in rows: w.writerow(row)

async def collect(path, symbols=None):
    cfg = TickSourceConfig(source_id='csv', symbols=symbols or [])
    src = CSVReplaySource(cfg, path=path, speed=0.0)
    ticks = []
    src.on_tick(ticks.append)
    await src.connect()
    return ticks

@pytest.mark.asyncio
async def test_utf8_sin_bom(tmp_path):
    p = tmp_path / 't.csv'
    write_csv(p, BASE_ROWS, ['timestamp','symbol','price','size'])
    assert len(await collect(p)) == 2

@pytest.mark.asyncio
async def test_utf8_con_bom(tmp_path):
    p = tmp_path / 't.csv'
    write_csv(p, BASE_ROWS, ['timestamp','symbol','price','size'], bom=True)
    ticks = await collect(p)
    assert len(ticks) == 2
    assert ticks[0].price  == 285.50
    assert ticks[0].symbol == 'GGAL'

@pytest.mark.asyncio
async def test_columnas_minimas_defaults(tmp_path):
    p = tmp_path / 't.csv'
    write_csv(p, BASE_ROWS, ['timestamp','symbol','price','size'])
    ticks = await collect(p)
    assert ticks[0].aggressor_side == 'unknown'
    assert ticks[0].bid_price is None

@pytest.mark.asyncio
async def test_columnas_completas(tmp_path):
    rows = [{'timestamp':'2026-05-15T14:01:00+00:00','symbol':'GGAL','price':'285.50','size':'50000',
             'bid_price':'285.40','bid_size':'10','ask_price':'285.60','ask_size':'15',
             'aggressor_side':'buy','aggressor_confidence':'quote','source':'etrade_ar','conditions':'','irregular':'false'}]
    p = tmp_path / 't.csv'
    write_csv(p, rows, FULL_COLS)
    t = (await collect(p))[0]
    assert t.aggressor_side       == 'buy'
    assert t.aggressor_confidence == 'quote'
    assert t.bid_price            == 285.40
    assert t.ask_price            == 285.60

@pytest.mark.asyncio
async def test_columnas_faltantes_error(tmp_path):
    p = tmp_path / 't.csv'
    write_csv(p, [{'foo':'bar'}], ['foo'])
    with pytest.raises(ValueError, match='le faltan columnas'):
        await collect(p)

@pytest.mark.asyncio
async def test_fila_invalida_descartada(tmp_path):
    rows = [
        {'timestamp':'2026-05-15T14:01:00+00:00','symbol':'GGAL','price':'INVALID','size':'50000'},
        {'timestamp':'2026-05-15T14:01:01+00:00','symbol':'GGAL','price':'285.60', 'size':'30000'},
    ]
    p = tmp_path / 't.csv'
    write_csv(p, rows, ['timestamp','symbol','price','size'])
    ticks = await collect(p)
    assert len(ticks) == 1
    assert ticks[0].price == 285.60

@pytest.mark.asyncio
async def test_filtro_por_simbolo(tmp_path):
    rows = [
        {'timestamp':'2026-05-15T14:01:00+00:00','symbol':'GGAL','price':'285.50','size':'50000'},
        {'timestamp':'2026-05-15T14:01:01+00:00','symbol':'YPFD','price':'9100.0','size':'10000'},
    ]
    p = tmp_path / 't.csv'
    write_csv(p, rows, ['timestamp','symbol','price','size'])
    ticks = await collect(p, symbols=['GGAL'])
    assert len(ticks) == 1
    assert ticks[0].symbol == 'GGAL'

@pytest.mark.asyncio
async def test_fixture_real():
    fixture = Path('tests/fixtures/ticks_ggal_20240115.csv')
    if not fixture.exists():
        pytest.skip('Fixture no encontrado')
    ticks = await collect(fixture)
    assert len(ticks) > 0
    # El fixture puede tener ticks con price=0 o size=0 con condiciones irregulares
    # (ej: condicion C=cash sale, T=extended hours) — el TickFilter los descarta en produccion.
    valid = [t for t in ticks if t.price > 0 and t.size > 0]
    assert len(valid) > 0

