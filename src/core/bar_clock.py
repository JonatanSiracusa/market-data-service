"""
Generacion de heartbeats periodicos para que los BarBuilders cierren barras
aunque no haya ticks nuevos. Intervalo default: 0.5s (soporta barras de 15s).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


class BarClock:
    """
    Corre un loop asyncio que llama a cada handler registrado
    cada interval_secs segundos.

    Los BarBuilders registran su metodo heartbeat() aqui.
    El intervalo debe ser menor al timeframe mas pequeno activo (15s).
    Default: 0.5s.
    """

    def __init__(self, interval_secs: float = 0.5) -> None:
        self._interval  = interval_secs
        self._handlers: list[Callable[[datetime], None]] = []
        self._running   = False
        self._task: asyncio.Task | None = None

    def register(self, handler: Callable[[datetime], None]) -> None:
        """Registra un handler. Puede llamarse antes o despues de run()."""
        self._handlers.append(handler)

    def unregister(self, handler: Callable[[datetime], None]) -> None:
        """Elimina un handler previamente registrado."""
        self._handlers = [h for h in self._handlers if h is not handler]

    async def run(self) -> None:
        """
        Loop principal. Ejecutar con asyncio.create_task(clock.run()).
        Llama a cada handler con el datetime UTC actual en cada iteracion.
        """
        self._running = True
        logger.info('BarClock iniciado (intervalo=%.1fs)', self._interval)

        while self._running:
            now = datetime.now(tz=timezone.utc)
            for handler in list(self._handlers):
                try:
                    handler(now)
                except Exception:
                    logger.exception('Error en handler del BarClock')
            await asyncio.sleep(self._interval)

        logger.info('BarClock detenido')

    def stop(self) -> None:
        self._running = False

    @property
    def handler_count(self) -> int:
        return len(self._handlers)
    
