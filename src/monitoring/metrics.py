"""
Metricas del MDS: contadores en memoria, sin dependencias externas.

Implementa una ventana deslizante de 60 segundos para calcular
ticks/seg y barras/min en tiempo real.

No usa Prometheus en v1. La estructura es compatible con una
migracion futura a prometheus-client.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from typing import Optional

logger = logging.getLogger(__name__)

# Ventana de tiempo para calcular tasas (segundos).
RATE_WINDOW_SECS = 60.0


@dataclass
class RateCounter:
    """
    Contador de eventos con calculo de tasa sobre una ventana deslizante.
    Thread-safe: el BarClock corre en asyncio pero el DDE en un hilo separado.
    """
    _window_secs: float = RATE_WINDOW_SECS
    _timestamps:  deque = field(default_factory=deque)
    _total:       int   = 0
    _lock:        Lock  = field(default_factory=Lock)

    def increment(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._timestamps.append(now)
            self._total += 1
            # Eliminamos timestamps fuera de la ventana.
            cutoff = now - self._window_secs
            while self._timestamps and self._timestamps[0] < cutoff:
                self._timestamps.popleft()

    @property
    def total(self) -> int:
        return self._total

    @property
    def rate(self) -> float:
        """Eventos por segundo en la ventana actual."""
        now = time.monotonic()
        with self._lock:
            cutoff = now - self._window_secs
            # Contamos eventos dentro de la ventana.
            in_window = sum(1 for ts in self._timestamps if ts >= cutoff)
            return round(in_window / self._window_secs, 2)


class MDSMetrics:
    """
    Metricas globales del Market Data Service.

    Un singleton por proceso — se crea en main.py y se pasa
    a los componentes que necesitan reportar metricas.
    """

    def __init__(self) -> None:
        # Ticks por fuente.
        self._ticks_received:  dict[str, RateCounter] = {}
        self._ticks_filtered:  dict[str, RateCounter] = {}

        # Barras por (symbol, timeframe).
        self._bars_emitted:    dict[str, RateCounter] = {}
        self._gaps_filled:     dict[str, int]         = {}

        # WebSocket.
        self.ws_clients_connected = 0
        self.ws_messages_sent     = RateCounter()

        # Persistencia.
        self.csv_rows_written: dict[str, int] = {}   # {'ticks': N, 'bars': N, 'orderflow': N}

        self._start_time = time.monotonic()

    # ── Ticks ─────────────────────────────────────────────────────────────────

    def tick_received(self, source_id: str) -> None:
        if source_id not in self._ticks_received:
            self._ticks_received[source_id] = RateCounter()
        self._ticks_received[source_id].increment()

    def tick_filtered(self, source_id: str) -> None:
        if source_id not in self._ticks_filtered:
            self._ticks_filtered[source_id] = RateCounter()
        self._ticks_filtered[source_id].increment()

    # ── Barras ────────────────────────────────────────────────────────────────

    def bar_emitted(self, symbol: str, timeframe: str, is_gap: bool) -> None:
        key = f'{symbol}/{timeframe}'
        if key not in self._bars_emitted:
            self._bars_emitted[key] = RateCounter()
        self._bars_emitted[key].increment()
        if is_gap:
            self._gaps_filled[key] = self._gaps_filled.get(key, 0) + 1

    # ── WebSocket ─────────────────────────────────────────────────────────────

    def ws_client_connected(self) -> None:
        self.ws_clients_connected += 1

    def ws_client_disconnected(self) -> None:
        self.ws_clients_connected = max(0, self.ws_clients_connected - 1)

    def ws_message_sent(self) -> None:
        self.ws_messages_sent.increment()

    # ── Persistencia ──────────────────────────────────────────────────────────

    def csv_written(self, type_: str, n: int = 1) -> None:
        self.csv_rows_written[type_] = self.csv_rows_written.get(type_, 0) + n

    # ── Consultas ─────────────────────────────────────────────────────────────

    def snapshot(self) -> dict:
        """
        Retorna un snapshot completo de todas las metricas.
        Formato plano, apto para serializar a JSON.
        """
        uptime = round(time.monotonic() - self._start_time, 1)

        ticks_by_source = {
            sid: {
                'total':    c.total,
                'rate_per_sec': c.rate,
                'filtered': self._ticks_filtered.get(sid, RateCounter()).total,
            }
            for sid, c in self._ticks_received.items()
        }

        bars_by_key = {
            key: {
                'total':    c.total,
                'rate_per_min': round(c.rate * 60, 2),
                'gaps':     self._gaps_filled.get(key, 0),
            }
            for key, c in self._bars_emitted.items()
        }

        return {
            'uptime_secs':           uptime,
            'ticks':                 ticks_by_source,
            'bars':                  bars_by_key,
            'ws_clients_connected':  self.ws_clients_connected,
            'ws_messages_sent':      self.ws_messages_sent.total,
            'ws_rate_per_sec':       self.ws_messages_sent.rate,
            'csv_rows_written':      self.csv_rows_written,
        }

