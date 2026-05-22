"""
Tests de persistencia CSV: FileManager, TickWriter, BarWriter, OrderFlowWriter.
Todos usan tmp_path (directorio temporal de pytest) — no escriben en el proyecto.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone, date
from pathlib import Path

import pytest

from src.contracts import EnrichedTick, OHLCVBar
from src.persistence.file_manager import FileManager
from src.persistence.tick_writer import TickWriter, TickWriterManager
from src.persistence.bar_writer import BarWriter, BarWriterManager
from src.persistence.orderflow_writer import OrderFlowWriter, OrderFlowWriterManager


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ts(hour: int = 14, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2024, 1, 15, hour, minute, second, tzinfo=timezone.utc)


def _make_tick(
    symbol: str = 'GGAL',
    price:  float = 6415.0,
    size:   float = 50_000.0,
    ts:     datetime | None = None,
) -> EnrichedTick:
    return EnrichedTick(
        symbol=symbol, price=price, size=size,
        timestamp=ts or _ts(),
        source='etrade_ar',
        aggressor_side='buy', aggressor_confidence='quote',
        bid_price=6410.0, bid_size=22.0,
        ask_price=6420.0, ask_size=10.0,
    )


def _make_bar(
    symbol:    str   = 'GGAL',
    tf:        str   = '1m',
    ts:        datetime | None = None,
    is_gap:    bool  = False,
    delta:     float = 100_000.0,
) -> OHLCVBar:
    return OHLCVBar(
        symbol=symbol, timeframe=tf,
        timestamp=ts or _ts(14, 1),
        open=6400.0, high=6450.0, low=6390.0, close=6420.0,
        volume=500_000.0, buy_volume=300_000.0, sell_volume=200_000.0,
        delta=delta, cumulative_delta=150_000.0,
        delta_high=120_000.0, delta_low=-10_000.0,
        tick_count=42, is_gap=is_gap, source='etrade_ar',
    )


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


# ── Tests FileManager ─────────────────────────────────────────────────────────

class TestFileManager:

    def test_tick_path(self, tmp_path):
        fm   = FileManager(tmp_path)
        path = fm.tick_path('GGAL', date(2024, 1, 15))
        assert path == tmp_path / 'ticks' / 'GGAL' / '2024-01-15.csv'

    def test_bar_path(self, tmp_path):
        fm   = FileManager(tmp_path)
        path = fm.bar_path('GGAL', '5m', date(2024, 1, 15))
        assert path == tmp_path / 'bars' / 'GGAL' / '5m' / '2024-01-15.csv'

    def test_orderflow_path(self, tmp_path):
        fm   = FileManager(tmp_path)
        path = fm.orderflow_path('GGAL', '1m', date(2024, 1, 15))
        assert path == tmp_path / 'orderflow' / 'GGAL' / '1m' / '2024-01-15.csv'

    def test_crea_directorios(self, tmp_path):
        fm   = FileManager(tmp_path)
        path = fm.bar_path('GGAL', '5m', date(2024, 1, 15))
        assert path.parent.exists()

    def test_tick_path_desde_datetime(self, tmp_path):
        fm   = FileManager(tmp_path)
        path = fm.tick_path('GGAL', _ts(14, 0))
        assert '2024-01-15' in path.name

    def test_utc_date(self):
        ts   = datetime(2024, 1, 15, 14, 0, 0, tzinfo=timezone.utc)
        d    = FileManager.utc_date(ts)
        assert d == date(2024, 1, 15)

    def test_utc_date_sin_tz_asume_utc(self):
        ts = datetime(2024, 1, 15, 14, 0, 0)
        d  = FileManager.utc_date(ts)
        assert d == date(2024, 1, 15)


# ── Tests TickWriter ──────────────────────────────────────────────────────────

class TestTickWriter:

    def _writer(self, tmp_path) -> TickWriter:
        return TickWriter(
            symbol='GGAL',
            file_manager=FileManager(tmp_path),
            flush_every_n=1000,
            flush_every_s=999.0,
        )

    def test_escribe_tick_y_se_puede_leer(self, tmp_path):
        w = self._writer(tmp_path)
        w.write(_make_tick())
        w.close()

        path = FileManager(tmp_path).tick_path('GGAL', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 1
        assert rows[0]['symbol'] == 'GGAL'
        assert rows[0]['price']  == '6415.0'

    def test_escribe_multiples_ticks(self, tmp_path):
        w = self._writer(tmp_path)
        for i in range(5):
            w.write(_make_tick(price=6400.0 + i))
        w.close()

        path = FileManager(tmp_path).tick_path('GGAL', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 5

    def test_header_presente(self, tmp_path):
        w = self._writer(tmp_path)
        w.write(_make_tick())
        w.close()

        path = FileManager(tmp_path).tick_path('GGAL', date(2024, 1, 15))
        with open(path) as f:
            header = f.readline().strip()
        assert 'timestamp' in header
        assert 'price'     in header
        assert 'aggressor_side' in header

    def test_no_duplica_header_en_append(self, tmp_path):
        """Si el archivo ya existe, el header no se repite."""
        fm = FileManager(tmp_path)
        w  = self._writer(tmp_path)
        w.write(_make_tick())
        w.close()

        # Segundo writer sobre el mismo archivo.
        w2 = self._writer(tmp_path)
        w2.write(_make_tick(price=9999.0))
        w2.close()

        path = fm.tick_path('GGAL', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 2   # 2 ticks, no header duplicado

    def test_bid_ask_none_escribe_vacio(self, tmp_path):
        tick = EnrichedTick(
            symbol='GGAL', price=100.0, size=1000.0,
            timestamp=_ts(), source='etrade_ar',
            aggressor_side='unknown', aggressor_confidence='unknown',
        )
        w = self._writer(tmp_path)
        w.write(tick)
        w.close()

        path = FileManager(tmp_path).tick_path('GGAL', date(2024, 1, 15))
        rows = _read_csv(path)
        assert rows[0]['bid_price'] == ''
        assert rows[0]['ask_price'] == ''

    def test_rotacion_diaria(self, tmp_path):
        """Ticks de dias distintos van a archivos distintos."""
        fm = FileManager(tmp_path)
        w  = self._writer(tmp_path)
        w.write(_make_tick(ts=datetime(2024, 1, 15, 14, 0, tzinfo=timezone.utc)))
        w.write(_make_tick(ts=datetime(2024, 1, 16, 14, 0, tzinfo=timezone.utc)))
        w.close()

        path_15 = fm.tick_path('GGAL', date(2024, 1, 15))
        path_16 = fm.tick_path('GGAL', date(2024, 1, 16))
        assert len(_read_csv(path_15)) == 1
        assert len(_read_csv(path_16)) == 1

    def test_rows_written(self, tmp_path):
        w = self._writer(tmp_path)
        for _ in range(7):
            w.write(_make_tick())
        w.close()
        assert w.rows_written == 7

    def test_flush_por_n(self, tmp_path):
        """Con flush_every_n=2, el flush ocurre automaticamente."""
        w = TickWriter('GGAL', FileManager(tmp_path), flush_every_n=2, flush_every_s=999.0)
        w.write(_make_tick())
        w.write(_make_tick())
        # Despues de 2 ticks, flush automatico.
        assert w._pending == 0
        w.close()


# ── Tests TickWriterManager ───────────────────────────────────────────────────

class TestTickWriterManager:

    def test_escribe_multiples_simbolos(self, tmp_path):
        fm  = FileManager(tmp_path)
        mgr = TickWriterManager(fm)
        mgr.write(_make_tick('GGAL'))
        mgr.write(_make_tick('YPFD'))
        mgr.close_all()

        assert len(_read_csv(fm.tick_path('GGAL', date(2024, 1, 15)))) == 1
        assert len(_read_csv(fm.tick_path('YPFD', date(2024, 1, 15)))) == 1

    def test_total_rows(self, tmp_path):
        mgr = TickWriterManager(FileManager(tmp_path))
        for _ in range(3):
            mgr.write(_make_tick('GGAL'))
        for _ in range(2):
            mgr.write(_make_tick('YPFD'))
        mgr.close_all()
        assert mgr.total_rows == 5


# ── Tests BarWriter ───────────────────────────────────────────────────────────

class TestBarWriter:

    def _writer(self, tmp_path) -> BarWriter:
        return BarWriter(
            symbol='GGAL', timeframe='1m',
            file_manager=FileManager(tmp_path),
            flush_every_n=1000, flush_every_s=999.0,
        )

    def test_escribe_barra_y_se_puede_leer(self, tmp_path):
        w = self._writer(tmp_path)
        w.write(_make_bar())
        w.close()

        path = FileManager(tmp_path).bar_path('GGAL', '1m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 1
        assert rows[0]['symbol']    == 'GGAL'
        assert rows[0]['timeframe'] == '1m'
        assert rows[0]['close']     == '6420.0'
        assert rows[0]['delta']     == '100000.0'

    def test_campos_order_flow_presentes(self, tmp_path):
        w = self._writer(tmp_path)
        w.write(_make_bar())
        w.close()

        path = FileManager(tmp_path).bar_path('GGAL', '1m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert 'buy_volume'       in rows[0]
        assert 'sell_volume'      in rows[0]
        assert 'cumulative_delta' in rows[0]
        assert 'delta_high'       in rows[0]

    def test_rotacion_diaria(self, tmp_path):
        fm = FileManager(tmp_path)
        w  = self._writer(tmp_path)
        w.write(_make_bar(ts=datetime(2024, 1, 15, 14, 1, tzinfo=timezone.utc)))
        w.write(_make_bar(ts=datetime(2024, 1, 16, 14, 1, tzinfo=timezone.utc)))
        w.close()

        assert len(_read_csv(fm.bar_path('GGAL', '1m', date(2024, 1, 15)))) == 1
        assert len(_read_csv(fm.bar_path('GGAL', '1m', date(2024, 1, 16)))) == 1


# ── Tests BarWriterManager ────────────────────────────────────────────────────

class TestBarWriterManager:

    def test_escribe_multiples_timeframes(self, tmp_path):
        fm  = FileManager(tmp_path)
        mgr = BarWriterManager(fm)
        mgr.write(_make_bar('GGAL', '1m'))
        mgr.write(_make_bar('GGAL', '5m'))
        mgr.close_all()

        assert len(_read_csv(fm.bar_path('GGAL', '1m', date(2024, 1, 15)))) == 1
        assert len(_read_csv(fm.bar_path('GGAL', '5m', date(2024, 1, 15)))) == 1


# ── Tests OrderFlowWriter ─────────────────────────────────────────────────────

class TestOrderFlowWriter:

    def _writer(self, tmp_path) -> OrderFlowWriter:
        return OrderFlowWriter(
            symbol='GGAL', timeframe='1m',
            file_manager=FileManager(tmp_path),
            flush_every_n=1000, flush_every_s=999.0,
        )

    def test_escribe_orderflow(self, tmp_path):
        w = self._writer(tmp_path)
        w.write(_make_bar(delta=50_000.0))
        w.close()

        path = FileManager(tmp_path).orderflow_path('GGAL', '1m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 1
        assert rows[0]['delta']     == '50000.0'
        assert rows[0]['buy_pct']   != ''
        assert rows[0]['sell_pct']  != ''

    def test_calcula_porcentajes(self, tmp_path):
        w   = self._writer(tmp_path)
        bar = _make_bar()    # buy_volume=300k, sell_volume=200k, volume=500k
        w.write(bar)
        w.close()

        path = FileManager(tmp_path).orderflow_path('GGAL', '1m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert float(rows[0]['buy_pct'])  == pytest.approx(60.0, abs=0.1)
        assert float(rows[0]['sell_pct']) == pytest.approx(40.0, abs=0.1)

    def test_gaps_no_se_escriben(self, tmp_path):
        """Las barras de gap (sin ticks) no se persisten en orderflow."""
        mgr = OrderFlowWriterManager(FileManager(tmp_path))
        mgr.write(_make_bar(is_gap=True))
        mgr.close_all()

        path = FileManager(tmp_path).orderflow_path('GGAL', '1m', date(2024, 1, 15))
        assert not path.exists()

    def test_no_gaps_se_escriben(self, tmp_path):
        mgr = OrderFlowWriterManager(FileManager(tmp_path))
        mgr.write(_make_bar(is_gap=False))
        mgr.close_all()

        path = FileManager(tmp_path).orderflow_path('GGAL', '1m', date(2024, 1, 15))
        assert path.exists()
        assert len(_read_csv(path)) == 1
        

