"""Tests de FootprintBuilder."""

from __future__ import annotations

import pytest

from src.core.footprint_builder import FootprintBuilder
from src.contracts import FootprintBar
from tests.conftest import buy_tick, sell_tick, make_tick, ts


def make_fp(tick_size: float = 0.10) -> FootprintBuilder:
    return FootprintBuilder(symbol='GGAL', timeframe='1m', tick_size=tick_size)


# ─── Basico ───────────────────────────────────────────────────────────────────

def test_close_empty_returns_empty_footprint():
    fp = make_fp()
    bar = fp.close(ts(60))
    assert isinstance(bar, FootprintBar)
    assert bar.levels == ()


def test_single_buy_tick_creates_level():
    fp = make_fp(tick_size=0.10)
    fp.update(buy_tick(price=285.50, size=10_000))
    bar = fp.close(ts(60))
    assert len(bar.levels) == 1
    lvl = bar.levels[0]
    assert lvl.price      == pytest.approx(285.50)
    assert lvl.buy_volume == pytest.approx(10_000)
    assert lvl.sell_volume == 0.0


def test_single_sell_tick_creates_level():
    fp = make_fp(tick_size=0.10)
    fp.update(sell_tick(price=285.50, size=20_000))
    bar = fp.close(ts(60))
    lvl = bar.levels[0]
    assert lvl.sell_volume == pytest.approx(20_000)
    assert lvl.buy_volume  == 0.0


# ─── Agrupacion por tick_size ─────────────────────────────────────────────────

def test_ticks_at_same_rounded_price_accumulate():
    fp = make_fp(tick_size=0.10)
    fp.update(buy_tick(price=285.53, size=10_000))  # redondea a 285.50
    fp.update(buy_tick(price=285.48, size=5_000))   # redondea a 285.50
    bar = fp.close(ts(60))
    assert len(bar.levels) == 1
    assert bar.levels[0].buy_volume == pytest.approx(15_000)


def test_ticks_at_different_levels_create_separate_entries():
    fp = make_fp(tick_size=0.10)
    fp.update(buy_tick(price=285.50, size=10_000))
    fp.update(buy_tick(price=285.60, size=5_000))
    bar = fp.close(ts(60))
    assert len(bar.levels) == 2


def test_levels_ordered_ascending_by_price():
    fp = make_fp(tick_size=0.10)
    fp.update(buy_tick(price=286.00, size=5_000))
    fp.update(buy_tick(price=285.50, size=10_000))
    fp.update(buy_tick(price=285.80, size=8_000))
    bar = fp.close(ts(60))
    prices = [lvl.price for lvl in bar.levels]
    assert prices == sorted(prices)


# ─── Mix buy/sell en el mismo nivel ──────────────────────────────────────────

def test_buy_and_sell_at_same_level():
    fp = make_fp(tick_size=0.10)
    fp.update(buy_tick(price=285.50, size=30_000))
    fp.update(sell_tick(price=285.50, size=10_000))
    bar = fp.close(ts(60))
    lvl = bar.levels[0]
    assert lvl.buy_volume  == pytest.approx(30_000)
    assert lvl.sell_volume == pytest.approx(10_000)
    assert lvl.delta       == pytest.approx(20_000)


# ─── Tick 'unknown' se divide en mitades ─────────────────────────────────────

def test_unknown_aggressor_split_equally():
    fp = make_fp(tick_size=0.10)
    fp.update(make_tick(price=285.50, size=20_000))  # aggressor='unknown'
    bar = fp.close(ts(60))
    lvl = bar.levels[0]
    assert lvl.buy_volume  == pytest.approx(10_000)
    assert lvl.sell_volume == pytest.approx(10_000)


# ─── Imbalance ────────────────────────────────────────────────────────────────

def test_imbalanced_buy_level_detected():
    fp = FootprintBuilder(symbol='GGAL', timeframe='1m',
                          tick_size=0.10, imbalance_threshold=3.0)
    fp.update(buy_tick(price=285.50, size=30_000))
    fp.update(sell_tick(price=285.50, size=5_000))   # ratio 6:1 > 3.0
    bar = fp.close(ts(60))
    imb = bar.imbalanced_levels()
    assert len(imb) == 1
    assert imb[0]['side'] == 'buy'


def test_no_imbalance_below_threshold():
    fp = FootprintBuilder(symbol='GGAL', timeframe='1m',
                          tick_size=0.10, imbalance_threshold=3.0)
    fp.update(buy_tick(price=285.50, size=10_000))
    fp.update(sell_tick(price=285.50, size=5_000))   # ratio 2:1 < 3.0
    bar = fp.close(ts(60))
    assert bar.imbalanced_levels() == []


# ─── Reset en cada close ──────────────────────────────────────────────────────

def test_state_resets_after_close():
    fp = make_fp(tick_size=0.10)
    fp.update(buy_tick(price=285.50, size=10_000))
    fp.close(ts(60))   # resetea

    fp.update(buy_tick(price=286.00, size=5_000))
    bar2 = fp.close(ts(120))
    # Solo debe haber el tick de la segunda barra.
    assert len(bar2.levels) == 1
    assert bar2.levels[0].price == pytest.approx(286.00)


# ─── Metadata ─────────────────────────────────────────────────────────────────

def test_footprint_metadata():
    fp = make_fp(tick_size=0.10)
    bar = fp.close(ts(60))
    assert bar.symbol    == 'GGAL'
    assert bar.timeframe == '1m'
    assert bar.tick_size == pytest.approx(0.10)
    assert bar.timestamp == ts(60)

