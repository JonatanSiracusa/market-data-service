"""Tests de DeltaTracker."""

from __future__ import annotations

import pytest

from src.core.delta_tracker import DeltaTracker


@pytest.fixture
def dt() -> DeltaTracker:
    return DeltaTracker()


def test_initial_value_is_zero(dt):
    assert dt.current('GGAL') == 0.0


def test_update_accumulates(dt):
    assert dt.update('GGAL', 10_000) == pytest.approx(10_000)
    assert dt.update('GGAL', 5_000)  == pytest.approx(15_000)
    assert dt.update('GGAL', -8_000) == pytest.approx(7_000)


def test_current_does_not_mutate(dt):
    dt.update('GGAL', 10_000)
    dt.current('GGAL')
    assert dt.current('GGAL') == pytest.approx(10_000)


def test_reset_single_symbol(dt):
    dt.update('GGAL', 10_000)
    dt.update('YPFD', 5_000)
    dt.reset_session('GGAL')
    assert dt.current('GGAL') == 0.0
    assert dt.current('YPFD') == pytest.approx(5_000)


def test_reset_all_symbols(dt):
    dt.update('GGAL', 10_000)
    dt.update('YPFD', 5_000)
    dt.reset_session()
    assert dt.current('GGAL') == 0.0
    assert dt.current('YPFD') == 0.0


def test_state_is_per_symbol(dt):
    dt.update('GGAL', 10_000)
    dt.update('YPFD', -3_000)
    assert dt.current('GGAL') == pytest.approx(10_000)
    assert dt.current('YPFD') == pytest.approx(-3_000)


def test_negative_delta_accumulates(dt):
    dt.update('GGAL', -10_000)
    dt.update('GGAL', -5_000)
    assert dt.current('GGAL') == pytest.approx(-15_000)
    
