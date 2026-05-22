"""
Seguimiento del delta acumulado por simbolo a lo largo de la sesion.
Se resetea al inicio de cada sesion de mercado.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class DeltaTracker:
    """
    Mantiene el cumulative delta por simbolo.

    El delta de cada barra es buy_volume - sell_volume.
    El cumulative_delta es la suma de todos los deltas desde el inicio de sesion.

    TickRouter llama a update() al cerrar cada barra y a reset_session()
    al detectar el inicio de una nueva sesion de mercado.
    """

    def __init__(self) -> None:
        self._cumulative: dict[str, float] = {}

    def update(self, symbol: str, bar_delta: float) -> float:
        """
        Agrega bar_delta al acumulado del simbolo.
        Retorna el nuevo cumulative_delta.
        """
        prev = self._cumulative.get(symbol, 0.0)
        new  = prev + bar_delta
        self._cumulative[symbol] = new
        return new

    def current(self, symbol: str) -> float:
        """Retorna el cumulative_delta actual sin modificarlo."""
        return self._cumulative.get(symbol, 0.0)

    def reset_session(self, symbol: str | None = None) -> None:
        """
        Resetea el acumulado.
        Si symbol es None, resetea todos los simbolos.
        """
        if symbol is None:
            self._cumulative.clear()
            logger.info('DeltaTracker: sesion reseteada para todos los simbolos')
        else:
            self._cumulative[symbol] = 0.0
            logger.info('DeltaTracker: sesion reseteada para %s', symbol)


