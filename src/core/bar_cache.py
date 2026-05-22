"""
Ring buffer de barras cerradas por (symbol, timeframe).
Permite a los nuevos clientes WebSocket recibir las ultimas N barras
al conectarse sin esperar la proxima barra cerrada.
"""

from __future__ import annotations

import logging
from collections import deque

from ..contracts import OHLCVBar

logger = logging.getLogger(__name__)


class BarCache:
    """
    Ring buffer de OHLCVBar por (symbol, timeframe).
    Thread-safe para lecturas concurrentes desde el event loop asyncio.
    No requiere locks porque asyncio es single-threaded.
    """

    def __init__(self, max_bars: int = 1000) -> None:
        self._max  = max_bars
        self._data: dict[str, deque[OHLCVBar]] = {}

    # ─── API publica ─────────────────────────────────────────────────────────

    def push(self, bar: OHLCVBar) -> None:
        key = self._key(bar.symbol, bar.timeframe)
        if key not in self._data:
            self._data[key] = deque(maxlen=self._max)
        self._data[key].append(bar)

    def latest(self, symbol: str, timeframe: str) -> OHLCVBar | None:
        q = self._data.get(self._key(symbol, timeframe))
        return q[-1] if q else None

    def last_n(self, symbol: str, timeframe: str, n: int) -> list[OHLCVBar]:
        q = self._data.get(self._key(symbol, timeframe), deque())
        return list(q)[-n:]

    def symbols(self) -> list[str]:
        """Lista de simbolos con al menos una barra en cache."""
        seen: set[str] = set()
        result: list[str] = []
        for key in self._data:
            sym = key.split('_')[0]
            if sym not in seen:
                seen.add(sym)
                result.append(sym)
        return result

    # ─── Helpers privados ─────────────────────────────────────────────────────

    @staticmethod
    def _key(symbol: str, timeframe: str) -> str:
        return f'{symbol}_{timeframe}'


