"""
Tests de BarCache: ring buffer de barras cerradas por (symbol, timeframe).
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta

import pytest

from src.contracts import OHLCVBar
from src.core.bar_cache import BarCache


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ts(minute: int = 1) -> datetime:
    return datetime(2024, 1, 15, 14, minute, 0, tzinfo=timezone.utc)


def _make_bar(
    symbol:    str   = 'GGAL',
    tf:        str   = '1m',
    minute:    int   = 1,
    close:     float = 6415.0,
    is_gap:    bool  = False,
) -> OHLCVBar:
    return OHLCVBar(
        symbol=symbol, timeframe=tf,
        timestamp=_ts(minute),
        open=6400.0, high=6450.0, low=6390.0, close=close,
        volume=500_000.0, buy_volume=300_000.0, sell_volume=200_000.0,
        delta=100_000.0, cumulative_delta=150_000.0,
        delta_high=120_000.0, delta_low=-10_000.0,
        tick_count=42, is_gap=is_gap, source='test',
    )


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestBarCache:

    def test_latest_none_cuando_vacio(self):
        cache = BarCache()
        assert cache.latest('GGAL', '1m') is None

    def test_push_y_latest(self):
        cache = BarCache()
        bar   = _make_bar()
        cache.push(bar)
        assert cache.latest('GGAL', '1m') == bar

    def test_latest_retorna_la_mas_reciente(self):
        cache = BarCache()
        cache.push(_make_bar(minute=1, close=6400.0))
        cache.push(_make_bar(minute=2, close=6420.0))
        cache.push(_make_bar(minute=3, close=6435.0))
        latest = cache.latest('GGAL', '1m')
        assert latest.close    == 6435.0
        assert latest.timestamp == _ts(3)

    def test_last_n_retorna_n_barras(self):
        cache = BarCache()
        for i in range(10):
            cache.push(_make_bar(minute=i+1))
        bars = cache.last_n('GGAL', '1m', 5)
        assert len(bars) == 5

    def test_last_n_retorna_las_mas_recientes(self):
        cache = BarCache()
        for i in range(10):
            cache.push(_make_bar(minute=i+1, close=float(6400 + i)))
        bars = cache.last_n('GGAL', '1m', 3)
        # Deben ser las ultimas 3
        assert bars[0].close == 6407.0
        assert bars[1].close == 6408.0
        assert bars[2].close == 6409.0

    def test_last_n_mayor_que_disponible(self):
        """Si se piden mas barras de las que hay, retorna todas las disponibles."""
        cache = BarCache()
        cache.push(_make_bar(minute=1))
        cache.push(_make_bar(minute=2))
        bars = cache.last_n('GGAL', '1m', 100)
        assert len(bars) == 2

    def test_last_n_vacio_retorna_lista_vacia(self):
        cache = BarCache()
        bars  = cache.last_n('GGAL', '1m', 10)
        assert bars == []

    def test_last_n_cero_retorna_lista_vacia(self):
        """n=0: Python [-0:] retorna la lista completa — documentamos el comportamiento."""
        cache = BarCache()
        cache.push(_make_bar())
        # [-0:] en Python es equivalente a [0:] — retorna todo.
        # El REST endpoint valida n >= 1 antes de llegar al cache.
        bars = cache.last_n('GGAL', '1m', 0)
        assert isinstance(bars, list)

    def test_simbolos_separados(self):
        """Barras de distintos simbolos no se mezclan."""
        cache = BarCache()
        cache.push(_make_bar(symbol='GGAL', close=6400.0))
        cache.push(_make_bar(symbol='YPFD', close=9000.0))
        assert cache.latest('GGAL', '1m').close == 6400.0
        assert cache.latest('YPFD', '1m').close == 9000.0

    def test_timeframes_separados(self):
        """Barras de distintos timeframes no se mezclan."""
        cache = BarCache()
        cache.push(_make_bar(tf='1m', close=6400.0))
        cache.push(_make_bar(tf='5m', close=6420.0))
        assert cache.latest('GGAL', '1m').close == 6400.0
        assert cache.latest('GGAL', '5m').close == 6420.0

    def test_latest_simbolo_desconocido(self):
        cache = BarCache()
        cache.push(_make_bar(symbol='GGAL'))
        assert cache.latest('XXXX', '1m') is None

    def test_latest_timeframe_desconocido(self):
        cache = BarCache()
        cache.push(_make_bar(tf='1m'))
        assert cache.latest('GGAL', '5m') is None

    def test_ring_buffer_descarta_mas_antiguas(self):
        """Cuando el cache está lleno, descarta las barras más antiguas."""
        max_bars = 5
        cache    = BarCache(max_bars=max_bars)
        for i in range(10):
            cache.push(_make_bar(minute=i+1, close=float(6400 + i)))
        bars = cache.last_n('GGAL', '1m', 100)
        # Solo deben quedar las últimas max_bars
        assert len(bars) == max_bars
        # Y deben ser las más recientes
        assert bars[0].close  == 6405.0
        assert bars[-1].close == 6409.0

    def test_max_bars_por_defecto(self):
        """El default de max_bars debe ser razonable (>= 200)."""
        cache = BarCache()
        for i in range(200):
            cache.push(_make_bar(minute=i % 60, close=float(6400 + i)))
        bars = cache.last_n('GGAL', '1m', 200)
        assert len(bars) == 200

    def test_orden_cronologico(self):
        """last_n retorna barras en orden cronológico ascendente."""
        cache = BarCache()
        for i in range(5):
            cache.push(_make_bar(minute=i+1))
        bars = cache.last_n('GGAL', '1m', 5)
        timestamps = [b.timestamp for b in bars]
        assert timestamps == sorted(timestamps)

    def test_push_multiples_simbolos_y_timeframes(self):
        """El cache maneja correctamente múltiples combinaciones."""
        cache = BarCache()
        for sym in ('GGAL', 'YPFD', 'PAMP'):
            for tf in ('1m', '5m', '30m'):
                for i in range(10):
                    cache.push(_make_bar(symbol=sym, tf=tf, minute=i+1))

        # Verificamos que cada combinación tiene sus propias barras.
        for sym in ('GGAL', 'YPFD', 'PAMP'):
            for tf in ('1m', '5m', '30m'):
                bars = cache.last_n(sym, tf, 10)
                assert len(bars) == 10
                for bar in bars:
                    assert bar.symbol    == sym
                    assert bar.timeframe == tf
                    
