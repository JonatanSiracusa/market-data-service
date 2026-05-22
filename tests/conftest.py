"""
Fixtures compartidos para todos los tests del MDS.
Usamos timestamps fijos y ticks deterministicos para garantizar reproducibilidad.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.contracts import EnrichedTick

# Timestamp base: 2024-01-15 14:00:00 UTC
# Equivale a 11:00:00 ART (apertura del MERV)
T0 = datetime(2024, 1, 15, 14, 0, 0, tzinfo=timezone.utc)


def ts(offset_secs: float) -> datetime:
    """Retorna T0 + offset_secs. Util para construir series de ticks."""
    from datetime import timedelta
    return T0 + timedelta(seconds=offset_secs)


def make_tick(
    price:        float,
    size:         float = 10_000.0,
    symbol:       str   = 'GGAL',
    offset_secs:  float = 0.0,
    bid_price:    float | None = None,
    ask_price:    float | None = None,
    bid_size:     float | None = None,
    ask_size:     float | None = None,
    conditions:   tuple[str, ...] = (),
    irregular:    bool = False,
    source:       str  = 'csv',
    aggressor_side: str = 'unknown',
) -> EnrichedTick:
    """Factory de EnrichedTick para tests. Valores razonables por defecto."""
    return EnrichedTick(
        symbol=symbol,
        price=price,
        size=size,
        timestamp=ts(offset_secs),
        source=source,
        aggressor_side=aggressor_side,    # type: ignore[arg-type]
        aggressor_confidence='unknown',   # type: ignore[arg-type]
        bid_price=bid_price,
        bid_size=bid_size,
        ask_price=ask_price,
        ask_size=ask_size,
        conditions=conditions,
        irregular=irregular,
    )


def buy_tick(price: float, size: float = 10_000.0,
             offset_secs: float = 0.0, **kw) -> EnrichedTick:
    """Tick con aggressor_side='buy' y confidence='quote'."""
    import dataclasses
    t = make_tick(price, size, offset_secs=offset_secs, **kw)
    return dataclasses.replace(t, aggressor_side='buy', aggressor_confidence='quote')


def sell_tick(price: float, size: float = 10_000.0,
              offset_secs: float = 0.0, **kw) -> EnrichedTick:
    """Tick con aggressor_side='sell' y confidence='quote'."""
    import dataclasses
    t = make_tick(price, size, offset_secs=offset_secs, **kw)
    return dataclasses.replace(t, aggressor_side='sell', aggressor_confidence='quote')


# ─── Fixtures de pytest ───────────────────────────────────────────────────────

@pytest.fixture
def t0() -> datetime:
    return T0


@pytest.fixture
def simple_buy_tick() -> EnrichedTick:
    return buy_tick(price=285.50, size=50_000)


@pytest.fixture
def simple_sell_tick() -> EnrichedTick:
    return sell_tick(price=285.40, size=30_000)

