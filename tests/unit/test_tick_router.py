"""Tests de TickRouter — orquestacion completa del pipeline."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.contracts import BookSnapshot, FootprintBar, OHLCVBar
from src.core.bar_cache import BarCache
from src.core.bar_clock import BarClock
from src.core.tick_router import TickRouter
from tests.conftest import buy_tick, make_tick, sell_tick, ts


def make_router(fill_gaps: bool = True) -> tuple[TickRouter, BarCache]:
    cache = BarCache()
    clock = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=fill_gaps)
    router.subscribe_symbol('GGAL', ['1m', '5m'], tick_size=0.10)
    return router, cache


# ─── Filtrado ─────────────────────────────────────────────────────────────────

def test_irregular_tick_does_not_reach_builder():
    router, cache = make_router()
    bars: list[OHLCVBar] = []
    router.on_bar(bars.append)

    router.route(make_tick(price=0.0, size=10_000))        # precio invalido
    router.route(make_tick(price=285.50, irregular=True))  # irregular

    # Ni un tick valido llego al builder → sin barras.
    router.route(make_tick(price=290.0, offset_secs=65))   # cierra
    assert all(b.tick_count == 0 or b.is_gap for b in bars)


# ─── Clasificacion ────────────────────────────────────────────────────────────

def test_router_classifies_aggressor():
    router, cache = make_router()
    ticks: list = []
    router.on_tick(ticks.append)

    router.route(make_tick(price=285.90, bid_price=285.80, ask_price=285.90))
    assert ticks[0].aggressor_side == 'buy'
    assert ticks[0].aggressor_confidence == 'quote'


# ─── Emision de barras ────────────────────────────────────────────────────────

def test_bar_emitted_when_period_closes():
    router, cache = make_router()
    bars: list[OHLCVBar] = []
    router.on_bar(bars.append)

    router.route(make_tick(price=285.50, size=10_000, offset_secs=5))
    router.route(make_tick(price=286.00, size=5_000, offset_secs=65))

    # Debe haber barras para 1m y 5m.
    one_min = [b for b in bars if b.timeframe == '1m']
    five_min = [b for b in bars if b.timeframe == '5m']
    assert len(one_min) >= 1
    # La barra de 5m aun no cerro (solo paso 1 minuto).
    assert len(five_min) == 0


def test_ohlcv_values_correct():
    router, cache = make_router()
    bars: list[OHLCVBar] = []
    router.on_bar(bars.append)

    # Proveemos bid/ask para que AggressorClassifier use modo 'quote' (determinista).
    router.route(make_tick(price=285.60, size=30_000, offset_secs=5,
                           bid_price=285.50, ask_price=285.60))   # buy (price==ask)
    router.route(make_tick(price=285.40, size=10_000, offset_secs=10,
                           bid_price=285.40, ask_price=285.50))   # sell (price==bid)
    router.route(make_tick(price=285.80, size=15_000, offset_secs=15,
                           bid_price=285.70, ask_price=285.80))   # buy (price==ask)

    # Cerramos via heartbeat para no contaminar el volumen de la barra.
    router.heartbeat_all(ts(61))

    one_min = [b for b in bars if b.timeframe == '1m'][0]
    assert one_min.open        == pytest.approx(285.60)
    assert one_min.high        == pytest.approx(285.80)
    assert one_min.low         == pytest.approx(285.40)
    assert one_min.close       == pytest.approx(285.80)
    assert one_min.buy_volume  == pytest.approx(45_000)
    assert one_min.sell_volume == pytest.approx(10_000)
    assert one_min.delta       == pytest.approx(35_000)


def test_cumulative_delta_accumulates_across_bars():
    router, cache = make_router()
    bars: list[OHLCVBar] = []
    router.on_bar(bars.append)

    # Barra 1 (14:00-14:01): buy 30k + sell 10k → delta +20k
    router.route(make_tick(price=285.60, size=30_000, offset_secs=5,
                           bid_price=285.50, ask_price=285.60))
    router.route(make_tick(price=285.40, size=10_000, offset_secs=10,
                           bid_price=285.40, ask_price=285.50))
    router.heartbeat_all(ts(61))   # cierra barra 1

    # Barra 2 (14:01-14:02): buy 15k + sell 10k → delta +5k
    router.route(make_tick(price=286.10, size=15_000, offset_secs=70,
                           bid_price=286.00, ask_price=286.10))
    router.route(make_tick(price=285.90, size=10_000, offset_secs=75,
                           bid_price=285.90, ask_price=286.00))
    router.heartbeat_all(ts(121))  # cierra barra 2

    one_min = [b for b in bars if b.timeframe == '1m']
    assert one_min[0].delta            == pytest.approx(20_000)
    assert one_min[0].cumulative_delta == pytest.approx(20_000)
    assert one_min[1].delta            == pytest.approx(5_000)
    assert one_min[1].cumulative_delta == pytest.approx(25_000)


# ─── Footprint ────────────────────────────────────────────────────────────────

def test_footprint_emitted_with_bar():
    router, cache = make_router()
    fps: list[FootprintBar] = []
    router.on_footprint(fps.append)

    router.route(buy_tick(price=285.50, size=10_000, offset_secs=5))
    router.route(make_tick(price=286.0, offset_secs=65))

    one_min_fp = [f for f in fps if f.timeframe == '1m']
    assert len(one_min_fp) >= 1


def test_footprint_has_same_timestamp_as_bar():
    router, cache = make_router()
    bars: list[OHLCVBar] = []
    fps: list[FootprintBar] = []
    router.on_bar(bars.append)
    router.on_footprint(fps.append)

    router.route(buy_tick(price=285.50, size=10_000, offset_secs=5))
    router.route(make_tick(price=286.0, offset_secs=65))

    bar_1m = next(b for b in bars if b.timeframe == '1m')
    fp_1m  = next(f for f in fps  if f.timeframe == '1m')
    assert bar_1m.timestamp == fp_1m.timestamp


# ─── Book ─────────────────────────────────────────────────────────────────────

def test_book_emitted_on_bid_ask_change():
    router, cache = make_router()
    snaps: list[BookSnapshot] = []
    router.on_book(snaps.append)

    router.route(make_tick(price=285.90, bid_price=285.80, ask_price=285.90,
                            bid_size=30_000, ask_size=20_000, offset_secs=0))
    router.route(make_tick(price=285.90, bid_price=285.85, ask_price=285.90,
                            bid_size=10_000, ask_size=20_000, offset_secs=1))
    assert len(snaps) == 2


def test_book_not_emitted_when_unchanged():
    router, cache = make_router()
    snaps: list[BookSnapshot] = []
    router.on_book(snaps.append)

    t = make_tick(price=285.90, bid_price=285.80, ask_price=285.90,
                  bid_size=30_000, ask_size=20_000)
    router.route(t)
    router.route(t)   # mismo book
    assert len(snaps) == 1


# ─── BarCache ─────────────────────────────────────────────────────────────────

def test_bars_stored_in_cache():
    router, cache = make_router()

    router.route(make_tick(price=285.50, offset_secs=5))
    router.route(make_tick(price=286.00, offset_secs=65))

    latest = cache.latest('GGAL', '1m')
    assert latest is not None
    assert latest.symbol    == 'GGAL'
    assert latest.timeframe == '1m'


# ─── Session rollover ─────────────────────────────────────────────────────────

def test_session_rollover_resets_cumulative_delta():
    # Usamos un router con un solo timeframe para aislar el DeltaTracker.
    # El comportamiento cross-TF del cumulative_delta se testa en integracion.
    cache = BarCache()
    clock = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock)
    router.subscribe_symbol('GGAL', ['1m'], tick_size=0.10)

    bars: list[OHLCVBar] = []
    router.on_bar(bars.append)

    # Dia 1 (14:00-14:01): buy 30k → delta +30k, cumulative +30k.
    router.route(make_tick(price=285.60, size=30_000, offset_secs=5,
                           bid_price=285.50, ask_price=285.60))
    router.heartbeat_all(ts(61))

    # Dia 2: primer tick un dia despues → rollover detectado, cumulative reseteado.
    router.route(make_tick(price=285.60, size=10_000, offset_secs=5 + 86400,
                           bid_price=285.50, ask_price=285.60))
    router.heartbeat_all(ts(61 + 86400))

    non_gap = [b for b in bars if b.timeframe == '1m' and not b.is_gap]
    assert non_gap[0].cumulative_delta == pytest.approx(30_000)
    # Despues del rollover el cumulative empieza en 0 → vale solo el delta del dia 2.
    assert non_gap[-1].cumulative_delta == pytest.approx(non_gap[-1].delta)


# ─── Simbolo no suscrito ──────────────────────────────────────────────────────

def test_tick_for_unknown_symbol_does_not_crash():
    router, cache = make_router()
    # YPFD no esta suscrito — no debe explotar.
    import dataclasses
    t = make_tick(price=1200.0, symbol='YPFD')
    router.route(t)  # no debe lanzar excepcion

