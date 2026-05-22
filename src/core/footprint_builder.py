"""
Construccion del FootprintBar para un (symbol, timeframe) dado.
Agrupa el volumen comprador y vendedor por nivel de precio.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime

from ..contracts import EnrichedTick, FootprintBar, FootprintLevel

logger = logging.getLogger(__name__)


class FootprintBuilder:
    """
    Acumula ticks en niveles de precio (redondeados al tick_size) para construir
    el FootprintBar al cierre de cada periodo.

    Una instancia por (symbol, timeframe).
    El cierre lo dispara TickRouter (no este builder) para garantizar que el
    footprint y la OHLCVBar tengan exactamente el mismo timestamp.
    """

    def __init__(
        self,
        symbol:              str,
        timeframe:           str,
        tick_size:           float,
        imbalance_threshold: float = 3.0,
    ) -> None:
        self.symbol              = symbol
        self.timeframe           = timeframe
        self._tick_size          = tick_size
        self._imbalance_threshold = imbalance_threshold

        # {precio_redondeado: [buy_volume, sell_volume]}
        self._levels: dict[float, list[float]] = defaultdict(lambda: [0.0, 0.0])

    # ─── API publica ─────────────────────────────────────────────────────────

    def update(self, tick: EnrichedTick) -> None:
        """Incorpora un tick al footprint en curso."""
        price_level = self._round_to_tick(tick.price)

        if tick.aggressor_side == 'buy':
            self._levels[price_level][0] += tick.size
        elif tick.aggressor_side == 'sell':
            self._levels[price_level][1] += tick.size
        else:
            # Ticks 'unknown' se distribuyen en ambos lados por igual.
            half = tick.size / 2
            self._levels[price_level][0] += half
            self._levels[price_level][1] += half

    def close(self, timestamp: datetime) -> FootprintBar:
        """
        Cierra el footprint actual, construye el FootprintBar y resetea el estado.
        Llamado por TickRouter en el mismo momento en que BarBuilder cierra su barra.
        """
        levels = tuple(
            FootprintLevel(
                price=price,
                buy_volume=vols[0],
                sell_volume=vols[1],
            )
            for price, vols in sorted(self._levels.items())
        )

        bar = FootprintBar(
            symbol=self.symbol,
            timeframe=self.timeframe,
            timestamp=timestamp,
            tick_size=self._tick_size,
            levels=levels,
            imbalance_threshold=self._imbalance_threshold,
        )

        self._levels = defaultdict(lambda: [0.0, 0.0])
        return bar

    # ─── Helpers privados ─────────────────────────────────────────────────────

    def _round_to_tick(self, price: float) -> float:
        """Redondea un precio al nivel mas cercano segun el tick_size."""
        if self._tick_size <= 0:
            return price
        return round(round(price / self._tick_size) * self._tick_size, 10)
    
