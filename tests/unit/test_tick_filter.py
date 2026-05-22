"""Tests de TickFilter."""

from __future__ import annotations

import pytest

from src.core.tick_filter import TickFilter
from tests.conftest import make_tick


@pytest.fixture
def flt() -> TickFilter:
    return TickFilter()


# ─── Ticks validos ────────────────────────────────────────────────────────────

def test_valid_tick_passes(flt):
    t = make_tick(price=285.50, size=10_000)
    assert flt.filter(t) is t


def test_valid_tick_is_valid(flt):
    assert flt.is_valid(make_tick(price=1.0, size=0.01))


# ─── Precio invalido ──────────────────────────────────────────────────────────

def test_zero_price_filtered(flt):
    assert flt.filter(make_tick(price=0.0, size=10_000)) is None


def test_negative_price_filtered(flt):
    assert flt.filter(make_tick(price=-1.0, size=10_000)) is None


def test_price_below_min_filtered():
    flt = TickFilter(min_price=1.0)
    assert flt.filter(make_tick(price=0.99, size=10_000)) is None


def test_price_at_min_passes():
    flt = TickFilter(min_price=1.0)
    assert flt.filter(make_tick(price=1.0, size=10_000)) is not None


# ─── Size invalido ────────────────────────────────────────────────────────────

def test_zero_size_filtered(flt):
    assert flt.filter(make_tick(price=285.50, size=0.0)) is None


def test_negative_size_filtered(flt):
    assert flt.filter(make_tick(price=285.50, size=-1.0)) is None


def test_min_size_respected():
    flt = TickFilter(min_size=100.0)
    assert flt.filter(make_tick(price=285.50, size=99.0)) is None
    assert flt.filter(make_tick(price=285.50, size=100.0)) is not None


# ─── Tick irregular ───────────────────────────────────────────────────────────

def test_irregular_flag_filtered(flt):
    t = make_tick(price=285.50, size=10_000, irregular=True)
    assert flt.filter(t) is None


def test_irregular_condition_filtered(flt):
    t = make_tick(price=285.50, size=10_000, conditions=('T',))
    assert flt.filter(t) is None


def test_multiple_conditions_one_irregular(flt):
    t = make_tick(price=285.50, size=10_000, conditions=('A', 'T'))
    assert flt.filter(t) is None


def test_unknown_condition_passes(flt):
    # Condiciones no conocidas no deben filtrar.
    t = make_tick(price=285.50, size=10_000, conditions=('X',))
    assert flt.filter(t) is t


def test_all_standard_irregular_conditions_filtered(flt):
    from src.contracts import IRREGULAR_CONDITIONS
    for code in IRREGULAR_CONDITIONS:
        t = make_tick(price=285.50, size=10_000, conditions=(code,))
        assert flt.filter(t) is None, f'Condicion {code!r} deberia filtrar'


def test_extra_irregular_conditions():
    flt = TickFilter(extra_irregular=frozenset(['X', 'Y']))
    assert flt.filter(make_tick(price=285.50, size=10_000, conditions=('X',))) is None
    # 'W' no esta en IRREGULAR_CONDITIONS ni en extra_irregular — debe pasar.
    assert flt.filter(make_tick(price=285.50, size=10_000, conditions=('W',))) is not None


# ─── Market hours filter ──────────────────────────────────────────────────────

def test_market_hours_filter_disabled_by_default(flt):
    # Sin market_hours_filter, el timestamp no importa.
    from datetime import time, timezone
    t = make_tick(price=285.50, size=10_000)
    assert flt.filter(t) is t


def test_market_hours_filter_outside_hours():
    from datetime import time
    # El tick de T0 (14:00 UTC = 11:00 ART) deberia pasar con open=11:00.
    flt = TickFilter(
        market_hours_filter=True,
        market_open=time(11, 0),
        market_close=time(17, 0),
    )
    t = make_tick(price=285.50, size=10_000, offset_secs=0)   # 11:00 ART
    assert flt.filter(t) is not None


def test_market_hours_filter_before_open():
    from datetime import time, timedelta, timezone
    from datetime import datetime
    import dataclasses
    flt = TickFilter(
        market_hours_filter=True,
        market_open=time(11, 0),
        market_close=time(17, 0),
    )
    # 10:59 ART = 13:59 UTC
    early_ts = datetime(2024, 1, 15, 13, 59, 0, tzinfo=timezone.utc)
    t = make_tick(price=285.50, size=10_000)
    t = dataclasses.replace(t, timestamp=early_ts)
    assert flt.filter(t) is None
    
