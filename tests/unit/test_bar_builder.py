"""Tests de BarBuilder."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.core.bar_builder import BarBuilder
from src.contracts import OHLCVBar
from tests.conftest import buy_tick, make_tick, sell_tick, ts, T0


def make_builder(tf: str = '1m', fill_gaps: bool = True) -> tuple[BarBuilder, list[OHLCVBar]]:
    """Retorna (builder, lista_de_barras_emitidas)."""
    emitted: list[OHLCVBar] = []
    b = BarBuilder(symbol='GGAL', timeframe=tf,
                   on_bar=emitted.append, fill_gaps=fill_gaps)
    return b, emitted


# ─── OHLCV basico ─────────────────────────────────────────────────────────────

def test_single_tick_no_bar_emitted():
    b, emitted = make_builder()
    b.update(make_tick(price=285.50, offset_secs=5))
    assert emitted == []


def test_bar_closes_on_next_period_tick():
    b, emitted = make_builder('1m')
    b.update(make_tick(price=285.50, offset_secs=5))
    b.update(make_tick(price=286.00, offset_secs=65))  # siguiente minuto
    assert len(emitted) == 1
    bar = emitted[0]
    assert bar.open  == 285.50
    assert bar.close == 285.50
    assert bar.high  == 285.50
    assert bar.low   == 285.50


def test_ohlcv_correctness():
    b, emitted = make_builder('1m')
    b.update(make_tick(price=285.50, offset_secs=5))
    b.update(make_tick(price=287.00, offset_secs=10))  # high
    b.update(make_tick(price=284.00, offset_secs=15))  # low
    b.update(make_tick(price=286.00, offset_secs=20))  # close
    b.update(make_tick(price=290.00, offset_secs=65))  # cierra la barra anterior
    bar = emitted[0]
    assert bar.open  == 285.50
    assert bar.high  == 287.00
    assert bar.low   == 284.00
    assert bar.close == 286.00


def test_volume_accumulates():
    b, emitted = make_builder('1m')
    b.update(make_tick(price=285.50, size=10_000, offset_secs=5))
    b.update(make_tick(price=286.00, size=20_000, offset_secs=10))
    b.update(make_tick(price=290.00, offset_secs=65))
    assert emitted[0].volume == 30_000


def test_tick_count():
    b, emitted = make_builder('1m')
    for i in range(5):
        b.update(make_tick(price=285.0 + i, offset_secs=i * 5))
    b.update(make_tick(price=290.00, offset_secs=65))
    assert emitted[0].tick_count == 5


# ─── Order flow ───────────────────────────────────────────────────────────────

def test_buy_sell_volume_accumulated():
    b, emitted = make_builder('1m')
    b.update(buy_tick(price=285.50, size=30_000, offset_secs=5))
    b.update(sell_tick(price=285.40, size=20_000, offset_secs=10))
    b.update(buy_tick(price=285.60, size=10_000, offset_secs=15))
    b.update(make_tick(price=290.0, offset_secs=65))
    bar = emitted[0]
    assert bar.buy_volume  == 40_000
    assert bar.sell_volume == 20_000


def test_delta_equals_buy_minus_sell():
    b, emitted = make_builder('1m')
    b.update(buy_tick(price=285.50, size=30_000, offset_secs=5))
    b.update(sell_tick(price=285.40, size=20_000, offset_secs=10))
    b.update(make_tick(price=290.0, offset_secs=65))
    bar = emitted[0]
    assert bar.delta == bar.buy_volume - bar.sell_volume


def test_delta_high_low_tracking():
    b, emitted = make_builder('1m')
    b.update(buy_tick(price=285.50, size=10_000, offset_secs=5))   # delta: +10k
    b.update(buy_tick(price=285.60, size=15_000, offset_secs=10))  # delta: +25k  high
    b.update(sell_tick(price=285.40, size=30_000, offset_secs=15)) # delta: -5k   low
    b.update(buy_tick(price=285.55, size=5_000, offset_secs=20))   # delta: 0k
    b.update(make_tick(price=290.0, offset_secs=65))
    bar = emitted[0]
    assert bar.delta_high == pytest.approx(25_000)
    assert bar.delta_low  == pytest.approx(-5_000)


# ─── Timestamp y alineacion de periodos ──────────────────────────────────────

def test_bar_timestamp_is_period_end():
    b, emitted = make_builder('1m')
    b.update(make_tick(price=285.50, offset_secs=5))   # en 14:00:05
    b.update(make_tick(price=286.00, offset_secs=65))  # en 14:01:05 → cierra la de 14:00
    # El periodo es 14:00-14:01 → timestamp del cierre = 14:01:00
    expected = datetime(2024, 1, 15, 14, 1, 0, tzinfo=timezone.utc)
    assert emitted[0].timestamp == expected


def test_15s_bar_alignment():
    b, emitted = make_builder('15s')
    b.update(make_tick(price=285.50, offset_secs=5))   # en 14:00:05 → periodo :00-:15
    b.update(make_tick(price=286.00, offset_secs=20))  # en 14:00:20 → cierra :00-:15
    expected = datetime(2024, 1, 15, 14, 0, 15, tzinfo=timezone.utc)
    assert emitted[0].timestamp == expected


def test_30s_bar_alignment():
    b, emitted = make_builder('30s')
    b.update(make_tick(price=285.50, offset_secs=5))   # en :00:05
    b.update(make_tick(price=286.00, offset_secs=35))  # en :00:35 → cierra :00-:30
    expected = datetime(2024, 1, 15, 14, 0, 30, tzinfo=timezone.utc)
    assert emitted[0].timestamp == expected


# ─── Gap filling ──────────────────────────────────────────────────────────────

def test_gap_bar_emitted_when_period_skipped():
    b, emitted = make_builder('1m', fill_gaps=True)
    b.update(make_tick(price=285.50, size=10_000, offset_secs=5))  # en 14:00
    b.update(make_tick(price=286.00, offset_secs=185))              # en 14:03 → 2 gaps
    # 1 barra real (14:00) + 2 gaps (14:01, 14:02)
    assert len(emitted) == 3
    assert emitted[0].is_gap is False
    assert emitted[1].is_gap is True
    assert emitted[2].is_gap is True


def test_gap_bar_uses_prev_close():
    b, emitted = make_builder('1m', fill_gaps=True)
    b.update(make_tick(price=285.50, size=10_000, offset_secs=5))
    b.update(make_tick(price=286.00, offset_secs=185))
    gap = emitted[1]
    assert gap.open  == 285.50
    assert gap.close == 285.50
    assert gap.volume == 0.0


def test_no_gap_without_fill_gaps():
    b, emitted = make_builder('1m', fill_gaps=False)
    b.update(make_tick(price=285.50, offset_secs=5))
    b.update(make_tick(price=286.00, offset_secs=185))
    # Solo la barra real; sin gaps.
    assert len(emitted) == 1


def test_no_gap_bar_before_first_tick():
    b, emitted = make_builder('1m', fill_gaps=True)
    # El primer tick no tiene prev_close, no puede generar gap.
    b.update(make_tick(price=285.50, offset_secs=185))
    b.update(make_tick(price=286.00, offset_secs=250))
    assert len(emitted) == 1
    assert emitted[0].is_gap is False


# ─── Heartbeat / BarClock ─────────────────────────────────────────────────────

def test_heartbeat_closes_bar():
    b, emitted = make_builder('1m')
    b.update(make_tick(price=285.50, offset_secs=5))
    # Heartbeat en 14:01:01 → cierra la barra de 14:00
    b.heartbeat(ts(61))
    assert len(emitted) == 1
    assert emitted[0].close == 285.50


def test_heartbeat_before_period_end_does_nothing():
    b, emitted = make_builder('1m')
    b.update(make_tick(price=285.50, offset_secs=5))
    b.heartbeat(ts(30))  # aun dentro del periodo
    assert emitted == []


def test_heartbeat_without_ticks_emits_gap():
    """Heartbeat con prev_close disponible genera una barra de gap."""
    b, emitted = make_builder('1m', fill_gaps=True)
    b.update(make_tick(price=285.50, offset_secs=5))
    b.heartbeat(ts(61))   # cierra la barra real
    b.heartbeat(ts(121))  # cierra el siguiente periodo (gap)
    assert len(emitted) == 2
    assert emitted[1].is_gap is True


# ─── is_gap flag ─────────────────────────────────────────────────────────────

def test_real_bar_is_not_gap():
    b, emitted = make_builder('1m')
    b.update(make_tick(price=285.50, offset_secs=5))
    b.heartbeat(ts(61))
    assert emitted[0].is_gap is False


