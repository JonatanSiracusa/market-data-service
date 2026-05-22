"""
Clase base abstracta para todas las fuentes de ticks del MDS.
Cada fuente concreta implementa connect() y disconnect().
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable

from src.contracts import EnrichedTick

logger = logging.getLogger(__name__)


@dataclass
class TickSourceConfig:
    """Configuracion base para cualquier fuente de ticks."""

    source_id: str              # identificador unico: 'etrade_ar', 'csv', etc.
    symbols:   list[str]        # lista de simbolos a suscribir (mayusculas)

    # Parametros opcionales de reconexion.
    # Cada fuente puede ignorarlos si no aplica.
    max_retries:   int   = 10
    base_delay_s:  float = 5.0


class TickSource(ABC):
    """
    Clase base para todas las fuentes de ticks.

    El contrato es simple:
    - registrar un handler con on_tick()
    - llamar a connect() para iniciar el streaming
    - llamar a disconnect() para detenerlo

    Cada fuente es responsable de producir EnrichedTick normalizados.
    El TickRouter no sabe ni le importa de donde vienen los ticks.
    """

    def __init__(self, config: TickSourceConfig) -> None:
        self.config    = config
        self._handler: Callable[[EnrichedTick], None] = lambda _: None
        self._running  = False

    # ── API publica ───────────────────────────────────────────────────────────

    def on_tick(self, handler: Callable[[EnrichedTick], None]) -> None:
        """Registra el handler que recibe cada tick emitido por la fuente."""
        self._handler = handler

    @property
    def source_id(self) -> str:
        return self.config.source_id

    @property
    def is_running(self) -> bool:
        return self._running

    @abstractmethod
    async def connect(self) -> None:
        """Conecta a la fuente y comienza a emitir ticks via el handler."""
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        """Desconecta de la fuente y detiene la emision de ticks."""
        ...

    # ── Metodo protegido para subclases ──────────────────────────────────────

    def _emit(self, tick: EnrichedTick) -> None:
        """Emite un tick al handler registrado. Llamado por las subclases."""
        try:
            self._handler(tick)
        except Exception:
            logger.exception(
                'Error en handler de tick (source=%s, symbol=%s)',
                self.config.source_id, tick.symbol,
            )

