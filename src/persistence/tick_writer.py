"""
Escritor de ticks en CSV con rotacion diaria.

Escribe EnrichedTick en archivos CSV bajo data/ticks/SYMBOL/YYYY-MM-DD.csv.
Rotacion automatica al cambiar de fecha UTC.
Flush configurable: cada N ticks o cada T segundos.
"""

from __future__ import annotations

import csv
import logging
import time
from datetime import date, timezone
from pathlib import Path
from typing import Optional, TextIO

from src.contracts import EnrichedTick
from src.persistence.file_manager import FileManager

logger = logging.getLogger(__name__)

# Columnas del CSV de ticks.
_TICK_COLUMNS = [
    'timestamp', 'symbol', 'price', 'size',
    'bid_price', 'bid_size', 'ask_price', 'ask_size',
    'aggressor_side', 'aggressor_confidence',
    'source', 'conditions', 'irregular',
]


def _file_missing_header(path: Path, expected_columns: list[str]) -> bool:
    """
    Retorna True si el archivo existe pero no tiene header valido.
    Detecta archivos creados sin header (ej: por versiones anteriores del writer).
    """
    try:
        with open(path, newline='', encoding='utf-8-sig') as f:
            first_line = f.readline().strip()
        if not first_line:
            return True
        # Si la primera columna esperada no esta en la primera linea, no hay header.
        return expected_columns[0] not in first_line
    except Exception:
        return False


class TickWriter:
    """
    Escribe EnrichedTick en CSV con rotacion diaria y flush periodico.

    Un TickWriter por simbolo. Se crea bajo demanda en TickWriterManager.
    """

    def __init__(
        self,
        symbol:        str,
        file_manager:  FileManager,
        flush_every_n: int   = 100,
        flush_every_s: float = 5.0,
    ) -> None:
        self._symbol       = symbol
        self._fm           = file_manager
        self._flush_n      = flush_every_n
        self._flush_s      = flush_every_s

        self._file:         Optional[TextIO]      = None
        self._writer:       Optional[csv.DictWriter] = None
        self._current_date: Optional[date]        = None
        self._pending:      int                   = 0
        self._last_flush:   float                 = time.monotonic()
        self._rows_written: int                   = 0

    # ── API publica ───────────────────────────────────────────────────────────

    def write(self, tick: EnrichedTick) -> None:
        """Escribe un tick. Rota el archivo si cambia la fecha UTC."""
        tick_date = FileManager.utc_date(tick.timestamp)
        self._ensure_file(tick_date)

        row = {
            'timestamp':           tick.timestamp.isoformat(),
            'symbol':              tick.symbol,
            'price':               tick.price,
            'size':                tick.size,
            'bid_price':           tick.bid_price if tick.bid_price is not None else '',
            'bid_size':            tick.bid_size  if tick.bid_size  is not None else '',
            'ask_price':           tick.ask_price if tick.ask_price is not None else '',
            'ask_size':            tick.ask_size  if tick.ask_size  is not None else '',
            'aggressor_side':      tick.aggressor_side,
            'aggressor_confidence': tick.aggressor_confidence,
            'source':              tick.source,
            'conditions':          '|'.join(tick.conditions),
            'irregular':           str(tick.irregular).lower(),
        }

        self._writer.writerow(row)
        self._pending     += 1
        self._rows_written += 1

        self._maybe_flush()

    def flush(self) -> None:
        """Fuerza el flush del buffer a disco."""
        if self._file:
            self._file.flush()
            self._pending   = 0
            self._last_flush = time.monotonic()

    def close(self) -> None:
        """Flushea y cierra el archivo actual."""
        self.flush()
        if self._file:
            self._file.close()
            self._file    = None
            self._writer  = None
        logger.debug('TickWriter cerrado: %s (%d filas)', self._symbol, self._rows_written)

    @property
    def rows_written(self) -> int:
        return self._rows_written

    # ── Internos ──────────────────────────────────────────────────────────────

    def _ensure_file(self, tick_date: date) -> None:
        """Abre o rota el archivo segun la fecha del tick."""
        if self._current_date == tick_date and self._file is not None:
            return

        # Cerramos el archivo anterior si existe.
        if self._file:
            self.flush()
            self._file.close()

        path       = self._fm.tick_path(self._symbol, tick_date)
        is_new     = not path.exists()
        self._file = open(path, 'a', newline='', encoding='utf-8')
        self._writer = csv.DictWriter(self._file, fieldnames=_TICK_COLUMNS)

        # Escribimos el header si el archivo es nuevo o si no tiene header.
        if is_new or _file_missing_header(path, _TICK_COLUMNS):
            self._writer.writeheader()

        self._current_date = tick_date
        logger.debug('TickWriter abierto: %s', path)

    def _maybe_flush(self) -> None:
        """Flushea si se alcanza el umbral de filas o de tiempo."""
        if self._pending >= self._flush_n:
            self.flush()
            return
        if time.monotonic() - self._last_flush >= self._flush_s:
            self.flush()


class TickWriterManager:
    """
    Gestiona un TickWriter por simbolo.
    Punto de entrada para escribir ticks desde el TickRouter.
    """

    def __init__(
        self,
        file_manager:  FileManager,
        flush_every_n: int   = 100,
        flush_every_s: float = 5.0,
    ) -> None:
        self._fm      = file_manager
        self._flush_n = flush_every_n
        self._flush_s = flush_every_s
        self._writers: dict[str, TickWriter] = {}

    def write(self, tick: EnrichedTick) -> None:
        """Escribe un tick. Crea el writer del simbolo si no existe."""
        if tick.symbol not in self._writers:
            self._writers[tick.symbol] = TickWriter(
                symbol=tick.symbol,
                file_manager=self._fm,
                flush_every_n=self._flush_n,
                flush_every_s=self._flush_s,
            )
        self._writers[tick.symbol].write(tick)

    def flush_all(self) -> None:
        for w in self._writers.values():
            w.flush()

    def close_all(self) -> None:
        for w in self._writers.values():
            w.close()
        self._total_rows_at_close = self.total_rows
        self._writers.clear()

    @property
    def total_rows(self) -> int:
        current = sum(w.rows_written for w in self._writers.values())
        return current + getattr(self, '_total_rows_at_close', 0)

