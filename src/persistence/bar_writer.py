"""
Escritor de barras OHLCV en CSV con rotacion diaria.

Escribe OHLCVBar en data/bars/SYMBOL/TF/YYYY-MM-DD.csv.
Un writer por (symbol, timeframe). Se crea bajo demanda.
"""

from __future__ import annotations

import csv
import logging
import time
from datetime import date
from typing import Optional, TextIO

from src.contracts import OHLCVBar
from src.persistence.file_manager import FileManager

logger = logging.getLogger(__name__)

_BAR_COLUMNS = [
    'timestamp', 'symbol', 'timeframe',
    'open', 'high', 'low', 'close', 'volume',
    'buy_volume', 'sell_volume',
    'delta', 'cumulative_delta', 'delta_high', 'delta_low',
    'tick_count', 'is_gap', 'source',
]


def _file_missing_header(path, expected_columns: list) -> bool:
    """Retorna True si el archivo no tiene header valido."""
    try:
        with open(path, newline='', encoding='utf-8-sig') as f:
            first_line = f.readline().strip()
        return not first_line or expected_columns[0] not in first_line
    except Exception:
        return False


class BarWriter:
    """Escribe OHLCVBar en CSV. Un writer por (symbol, timeframe)."""

    def __init__(
        self,
        symbol:        str,
        timeframe:     str,
        file_manager:  FileManager,
        flush_every_n: int   = 50,
        flush_every_s: float = 10.0,
    ) -> None:
        self._symbol    = symbol
        self._timeframe = timeframe
        self._fm        = file_manager
        self._flush_n   = flush_every_n
        self._flush_s   = flush_every_s

        self._file:         Optional[TextIO]         = None
        self._writer:       Optional[csv.DictWriter] = None
        self._current_date: Optional[date]           = None
        self._pending:      int                      = 0
        self._last_flush:   float                    = time.monotonic()
        self._rows_written: int                      = 0

    def write(self, bar: OHLCVBar) -> None:
        bar_date = FileManager.utc_date(bar.timestamp)
        self._ensure_file(bar_date)

        self._writer.writerow({
            'timestamp':        bar.timestamp.isoformat(),
            'symbol':           bar.symbol,
            'timeframe':        bar.timeframe,
            'open':             bar.open,
            'high':             bar.high,
            'low':              bar.low,
            'close':            bar.close,
            'volume':           bar.volume,
            'buy_volume':       bar.buy_volume,
            'sell_volume':      bar.sell_volume,
            'delta':            bar.delta,
            'cumulative_delta': bar.cumulative_delta,
            'delta_high':       bar.delta_high,
            'delta_low':        bar.delta_low,
            'tick_count':       bar.tick_count,
            'is_gap':           str(bar.is_gap).lower(),
            'source':           bar.source,
        })
        self._pending      += 1
        self._rows_written += 1
        self._maybe_flush()

    def flush(self) -> None:
        if self._file:
            self._file.flush()
            self._pending    = 0
            self._last_flush = time.monotonic()

    def close(self) -> None:
        self.flush()
        if self._file:
            self._file.close()
            self._file   = None
            self._writer = None

    @property
    def rows_written(self) -> int:
        return self._rows_written

    def _ensure_file(self, bar_date: date) -> None:
        if self._current_date == bar_date and self._file is not None:
            return
        if self._file:
            self.flush()
            self._file.close()
        path       = self._fm.bar_path(self._symbol, self._timeframe, bar_date)
        is_new     = not path.exists()
        self._file = open(path, 'a', newline='', encoding='utf-8')
        self._writer = csv.DictWriter(self._file, fieldnames=_BAR_COLUMNS)
        if is_new or _file_missing_header(path, list(self._writer.fieldnames)):
            self._writer.writeheader()
        self._current_date = bar_date
        logger.debug('BarWriter abierto: %s', path)

    def _maybe_flush(self) -> None:
        if self._pending >= self._flush_n:
            self.flush()
        elif time.monotonic() - self._last_flush >= self._flush_s:
            self.flush()


class BarWriterManager:
    """
    Gestiona un BarWriter por (symbol, timeframe).
    Punto de entrada para escribir barras desde el TickRouter.
    """

    def __init__(
        self,
        file_manager:  FileManager,
        flush_every_n: int   = 50,
        flush_every_s: float = 10.0,
    ) -> None:
        self._fm      = file_manager
        self._flush_n = flush_every_n
        self._flush_s = flush_every_s
        self._writers: dict[tuple[str, str], BarWriter] = {}

    def write(self, bar: OHLCVBar) -> None:
        key = (bar.symbol, bar.timeframe)
        if key not in self._writers:
            self._writers[key] = BarWriter(
                symbol=bar.symbol,
                timeframe=bar.timeframe,
                file_manager=self._fm,
                flush_every_n=self._flush_n,
                flush_every_s=self._flush_s,
            )
        self._writers[key].write(bar)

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

