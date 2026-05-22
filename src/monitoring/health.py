"""
Monitoreo del estado de las fuentes de datos del MDS.

Rastrea por cada fuente:
    - Estado de conexion (connected / disconnected / starting)
    - Ultimo tick recibido y lag en segundos
    - Contadores de ticks y errores
    - Deteccion de fuentes "stale" (sin datos por demasiado tiempo)
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

# Segundos sin datos antes de considerar una fuente como stale.
DEFAULT_STALE_SECS = 60.0


@dataclass
class SourceHealth:
    """Estado actual de una fuente de datos."""

    source_id:    str
    status:       str = 'starting'      # 'starting' | 'connected' | 'disconnected' | 'stale' | 'error'
    last_error:   Optional[str] = None

    # Timestamps
    connected_at:   Optional[float] = None   # time.monotonic()
    last_tick_at:   Optional[float] = None   # time.monotonic()
    last_tick_wall: Optional[datetime] = None  # datetime UTC para el REST

    # Contadores
    ticks_total:  int = 0
    errors_total: int = 0

    @property
    def tick_lag_secs(self) -> Optional[float]:
        """Segundos desde el ultimo tick. None si nunca hubo ticks."""
        if self.last_tick_at is None:
            return None
        return round(time.monotonic() - self.last_tick_at, 1)

    @property
    def uptime_secs(self) -> Optional[float]:
        """Segundos desde que la fuente se conecto. None si nunca conecto."""
        if self.connected_at is None:
            return None
        return round(time.monotonic() - self.connected_at, 1)

    def is_stale(self, stale_secs: float = DEFAULT_STALE_SECS) -> bool:
        """True si no hubo ticks en los ultimos stale_secs segundos."""
        lag = self.tick_lag_secs
        return lag is not None and lag > stale_secs

    def to_dict(self) -> dict:
        return {
            'source_id':    self.source_id,
            'status':       self.status,
            'tick_lag_secs': self.tick_lag_secs,
            'ticks_total':  self.ticks_total,
            'errors_total': self.errors_total,
            'last_tick_at': self.last_tick_wall.isoformat() if self.last_tick_wall else None,
            'uptime_secs':  self.uptime_secs,
            'last_error':   self.last_error,
        }


class HealthMonitor:
    """
    Registro central del estado de todas las fuentes activas.

    El TickRouter llama a on_tick() por cada tick procesado.
    Las fuentes llaman a on_connected() / on_disconnected() / on_error()
    cuando cambia su estado.

    El endpoint GET /health consulta get_all() para construir la respuesta.
    """

    def __init__(self, stale_secs: float = DEFAULT_STALE_SECS) -> None:
        self._stale_secs = stale_secs
        self._sources:   dict[str, SourceHealth] = {}
        self._start_time = time.monotonic()

    # ── Registro de fuentes ───────────────────────────────────────────────────

    def register(self, source_id: str) -> None:
        """Registra una fuente. Llamar al arrancar cada source."""
        if source_id not in self._sources:
            self._sources[source_id] = SourceHealth(source_id=source_id)
            logger.debug('HealthMonitor: fuente registrada: %s', source_id)

    # ── Callbacks de eventos ──────────────────────────────────────────────────

    def on_connected(self, source_id: str) -> None:
        h = self._get_or_create(source_id)
        h.status       = 'connected'
        h.connected_at = time.monotonic()
        h.last_error   = None
        logger.info('Fuente conectada: %s', source_id)

    def on_disconnected(self, source_id: str, reason: str = '') -> None:
        h = self._get_or_create(source_id)
        h.status     = 'disconnected'
        h.last_error = reason or None
        logger.warning('Fuente desconectada: %s — %s', source_id, reason)

    def on_error(self, source_id: str, error: str) -> None:
        h = self._get_or_create(source_id)
        h.status       = 'error'
        h.last_error   = error
        h.errors_total += 1
        logger.error('Error en fuente %s: %s', source_id, error)

    def on_tick(self, source_id: str) -> None:
        """Llamar por cada tick procesado. Actualiza el lag y el contador."""
        h = self._get_or_create(source_id)
        now          = time.monotonic()
        h.last_tick_at   = now
        h.last_tick_wall = datetime.now(tz=timezone.utc)
        h.ticks_total   += 1

        # Si estaba stale, lo marcamos como conectado de nuevo.
        if h.status == 'stale':
            h.status = 'connected'

    # ── Deteccion de stale ────────────────────────────────────────────────────

    def check_stale(self) -> list[str]:
        """
        Verifica si alguna fuente esta stale.
        Retorna lista de source_ids afectados.
        Llamar periodicamente desde el BarClock o un task de monitoreo.
        """
        stale = []
        for h in self._sources.values():
            if h.status == 'connected' and h.is_stale(self._stale_secs):
                h.status = 'stale'
                logger.warning(
                    'Fuente stale: %s (%.0fs sin datos)',
                    h.source_id, h.tick_lag_secs,
                )
                stale.append(h.source_id)
        return stale

    # ── Consultas ─────────────────────────────────────────────────────────────

    def get(self, source_id: str) -> Optional[SourceHealth]:
        return self._sources.get(source_id)

    def get_all(self) -> list[SourceHealth]:
        return list(self._sources.values())

    @property
    def overall_status(self) -> str:
        """
        Estado global del servicio:
            'ok'       — al menos una fuente conectada con datos recientes
            'degraded' — hay fuentes pero ninguna en estado ok
            'starting' — sin fuentes registradas todavia
        """
        if not self._sources:
            return 'starting'
        if any(h.status == 'connected' for h in self._sources.values()):
            return 'ok'
        return 'degraded'

    @property
    def uptime_secs(self) -> float:
        return round(time.monotonic() - self._start_time, 1)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _get_or_create(self, source_id: str) -> SourceHealth:
        if source_id not in self._sources:
            self._sources[source_id] = SourceHealth(source_id=source_id)
        return self._sources[source_id]

