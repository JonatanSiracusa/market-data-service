"""
Tests de FootprintWriter y FootprintWriterManager.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone, date
from pathlib import Path

import pytest

from src.contracts import FootprintBar, FootprintLevel
from src.persistence.file_manager import FileManager
from src.persistence.footprint_writer import FootprintWriter, FootprintWriterManager


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ts(hour: int = 14, minute: int = 1) -> datetime:
    return datetime(2024, 1, 15, hour, minute, 0, tzinfo=timezone.utc)


def _make_footprint(
    symbol:    str = 'GGAL',
    tf:        str = '5m',
    minute:    int = 1,
    n_levels:  int = 3,
) -> FootprintBar:
    levels = tuple(
        FootprintLevel(
            price=6200.0 + i * 10,
            buy_volume=float((i + 1) * 50_000),
            sell_volume=float((n_levels - i) * 30_000),
        )
        for i in range(n_levels)
    )
    return FootprintBar(
        symbol=symbol, timeframe=tf,
        timestamp=_ts(minute=minute),
        tick_size=0.01,
        levels=levels,
    )


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


# ── Tests FootprintWriter ─────────────────────────────────────────────────────

class TestFootprintWriter:

    def _writer(self, tmp_path) -> FootprintWriter:
        return FootprintWriter(
            symbol='GGAL', timeframe='5m',
            file_manager=FileManager(tmp_path),
            flush_every_n=1000, flush_every_s=999.0,
        )

    def test_escribe_niveles_del_footprint(self, tmp_path):
        w  = self._writer(tmp_path)
        fb = _make_footprint(n_levels=3)
        w.write(fb)
        w.close()

        path = FileManager(tmp_path).footprint_path('GGAL', '5m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 3   # un row por nivel de precio

    def test_columnas_correctas(self, tmp_path):
        w  = self._writer(tmp_path)
        w.write(_make_footprint())
        w.close()

        path = FileManager(tmp_path).footprint_path('GGAL', '5m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert 'price'       in rows[0]
        assert 'buy_volume'  in rows[0]
        assert 'sell_volume' in rows[0]
        assert 'delta'       in rows[0]
        assert 'tick_size'   in rows[0]
        assert 'timestamp'   in rows[0]

    def test_delta_calculado_correctamente(self, tmp_path):
        w  = self._writer(tmp_path)
        w.write(_make_footprint(n_levels=1))
        w.close()

        path = FileManager(tmp_path).footprint_path('GGAL', '5m', date(2024, 1, 15))
        rows = _read_csv(path)
        row  = rows[0]
        buy  = float(row['buy_volume'])
        sell = float(row['sell_volume'])
        delta = float(row['delta'])
        assert abs(delta - (buy - sell)) < 0.01

    def test_footprint_sin_niveles_no_escribe(self, tmp_path):
        w = self._writer(tmp_path)
        fb = FootprintBar(
            symbol='GGAL', timeframe='5m',
            timestamp=_ts(), tick_size=0.01,
            levels=(),
        )
        w.write(fb)
        w.close()

        path = FileManager(tmp_path).footprint_path('GGAL', '5m', date(2024, 1, 15))
        assert not path.exists()

    def test_multiples_barras_mismo_archivo(self, tmp_path):
        w = self._writer(tmp_path)
        w.write(_make_footprint(minute=1, n_levels=3))
        w.write(_make_footprint(minute=2, n_levels=4))
        w.close()

        path = FileManager(tmp_path).footprint_path('GGAL', '5m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 7   # 3 + 4 niveles

    def test_no_duplica_header(self, tmp_path):
        fm = FileManager(tmp_path)
        w1 = FootprintWriter('GGAL', '5m', fm, flush_every_n=1000)
        w1.write(_make_footprint(minute=1, n_levels=2))
        w1.close()

        w2 = FootprintWriter('GGAL', '5m', fm, flush_every_n=1000)
        w2.write(_make_footprint(minute=2, n_levels=2))
        w2.close()

        path = fm.footprint_path('GGAL', '5m', date(2024, 1, 15))
        rows = _read_csv(path)
        assert len(rows) == 4   # 2 + 2 niveles, sin header duplicado

    def test_rows_written(self, tmp_path):
        w = self._writer(tmp_path)
        w.write(_make_footprint(n_levels=5))
        w.close()
        assert w.rows_written == 5

    def test_rotacion_diaria(self, tmp_path):
        fm = FileManager(tmp_path)
        w  = FootprintWriter('GGAL', '5m', fm, flush_every_n=1000)

        fb1 = FootprintBar(
            symbol='GGAL', timeframe='5m',
            timestamp=datetime(2024, 1, 15, 14, 5, tzinfo=timezone.utc),
            tick_size=0.01,
            levels=(FootprintLevel(6235.0, 100_000, 50_000),),
        )
        fb2 = FootprintBar(
            symbol='GGAL', timeframe='5m',
            timestamp=datetime(2024, 1, 16, 14, 5, tzinfo=timezone.utc),
            tick_size=0.01,
            levels=(FootprintLevel(6240.0, 120_000, 60_000),),
        )
        w.write(fb1)
        w.write(fb2)
        w.close()

        path_15 = fm.footprint_path('GGAL', '5m', date(2024, 1, 15))
        path_16 = fm.footprint_path('GGAL', '5m', date(2024, 1, 16))
        assert len(_read_csv(path_15)) == 1
        assert len(_read_csv(path_16)) == 1


# ── Tests FootprintWriterManager ──────────────────────────────────────────────

class TestFootprintWriterManager:

    def test_crea_writer_por_clave(self, tmp_path):
        fm  = FileManager(tmp_path)
        mgr = FootprintWriterManager(fm)
        mgr.write(_make_footprint('GGAL', '5m',  n_levels=2))
        mgr.write(_make_footprint('GGAL', '1m',  n_levels=3))
        mgr.write(_make_footprint('YPFD', '5m',  n_levels=1))
        mgr.close_all()

        assert len(_read_csv(fm.footprint_path('GGAL', '5m', date(2024, 1, 15)))) == 2
        assert len(_read_csv(fm.footprint_path('GGAL', '1m', date(2024, 1, 15)))) == 3
        assert len(_read_csv(fm.footprint_path('YPFD', '5m', date(2024, 1, 15)))) == 1

    def test_total_rows_despues_de_close(self, tmp_path):
        mgr = FootprintWriterManager(FileManager(tmp_path))
        mgr.write(_make_footprint(n_levels=4))
        mgr.write(_make_footprint(minute=2, n_levels=3))
        mgr.close_all()
        assert mgr.total_rows == 7


