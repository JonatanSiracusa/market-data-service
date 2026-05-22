"""
Mantenimiento del snapshot L2 del order book por simbolo.
Detecta cambios y emite BookSnapshot cuando el book se modifica.
"""

from __future__ import annotations

import logging
from datetime import datetime

from ..contracts import BookLevel, BookSnapshot, EnrichedTick

logger = logging.getLogger(__name__)

# Maxima cantidad de niveles que guardamos por lado.
# [VERIFICAR ETRADE-AR] confirmar cuantos niveles entrega el feed.
MAX_LEVELS = 5


class BookManager:
    """
    Mantiene el ultimo snapshot del order book por simbolo.

    update_from_tick() toma el bid/ask del tick (nivel 1) y lo incorpora.
    update_l2() recibe los 5 niveles completos de bid y ask.

    Retorna un BookSnapshot solo cuando el book cambia para no inundar
    a los suscriptores con mensajes redundantes.
    """

    def __init__(self) -> None:
        # Ultimo snapshot por simbolo.
        self._last: dict[str, BookSnapshot] = {}

    # ─── API publica ─────────────────────────────────────────────────────────

    def update_from_tick(self, tick: EnrichedTick) -> BookSnapshot | None:
        """
        Actualiza el nivel 1 del book a partir de los datos del tick.
        Retorna BookSnapshot si el book cambio, None si no cambio.
        """
        if tick.bid_price is None or tick.ask_price is None:
            return None

        bids = (BookLevel(price=tick.bid_price, size=tick.bid_size or 0.0),)
        asks = (BookLevel(price=tick.ask_price, size=tick.ask_size or 0.0),)

        return self._maybe_emit(tick.symbol, tick.timestamp, bids, asks)

    def update_l2(
        self,
        symbol:    str,
        timestamp: datetime,
        bids:      list[tuple[float, float]],   # [(price, size), ...]
        asks:      list[tuple[float, float]],
    ) -> BookSnapshot | None:
        """
        Actualiza el book completo (hasta MAX_LEVELS niveles por lado).
        Retorna BookSnapshot si el book cambio, None si no cambio.
        """
        bid_levels = tuple(
            BookLevel(price=p, size=s)
            for p, s in sorted(bids, key=lambda x: -x[0])[:MAX_LEVELS]
        )
        ask_levels = tuple(
            BookLevel(price=p, size=s)
            for p, s in sorted(asks, key=lambda x: x[0])[:MAX_LEVELS]
        )
        return self._maybe_emit(symbol, timestamp, bid_levels, ask_levels)

    def latest(self, symbol: str) -> BookSnapshot | None:
        """Retorna el ultimo snapshot conocido para el simbolo."""
        return self._last.get(symbol)

    # ─── Helpers privados ─────────────────────────────────────────────────────

    def _maybe_emit(
        self,
        symbol:    str,
        timestamp: datetime,
        bids:      tuple[BookLevel, ...],
        asks:      tuple[BookLevel, ...],
    ) -> BookSnapshot | None:
        """Construye y retorna un snapshot solo si el book cambio."""
        snap = BookSnapshot(symbol=symbol, timestamp=timestamp, bids=bids, asks=asks)
        last = self._last.get(symbol)

        if last is not None and self._equal(last, snap):
            return None

        self._last[symbol] = snap
        return snap

    @staticmethod
    def _equal(a: BookSnapshot, b: BookSnapshot) -> bool:
        """Compara dos snapshots por contenido (ignora timestamp)."""
        return a.bids == b.bids and a.asks == b.asks

