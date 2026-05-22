"""
Escritor de order flow por barra en CSV con rotacion diaria.

Escribe metricas de order flow en data/orderflow/SYMBOL/TF/YYYY-MM-DD.csv.
Complementa al BarWriter — mismo timestamp, campos de delta y volumen
desglosados para analisis posterior.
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

_OF_COLUMNS = [
    'timestamp', 'symbol', 'timeframe',
    'delta', 'cumulative_delta', 'delta_high', 'delta_low',
    'buy_volume', 'sell_volume', 'volume',
    'buy_pct', 'sell_pct',
    'tick_count', 'is_gap',
]


def _file_missing_header(path, expected_columns: list) -> bool:
    """Retorna True si el archivo no tiene header valido."""
    try:
        with open(path, newline='', encoding='utf-8-sig') as f:
            first_line = f.readline().strip()
        return not first_line or expected_columns[0] not in first_line
    except Exception:
        return False


class OrderFlowWriter:
    """
    Escribe metricas de order flow por barra en CSV.
    Un writer por (symbol, timeframe).
    """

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

        # Calculamos los porcentajes de buy/sell.
        if bar.volume > 0:
            buy_pct  = round(bar.buy_volume  / bar.volume * 100, 2)
            sell_pct = round(bar.sell_volume / bar.volume * 100, 2)
        else:
            buy_pct = sell_pct = 0.0

        self._writer.writerow({
            'timestamp':        bar.timestamp.isoformat(),
            'symbol':           bar.symbol,
            'timeframe':        bar.timeframe,
            'delta':            bar.delta,
            'cumulative_delta': bar.cumulative_delta,
            'delta_high':       bar.delta_high,
            'delta_low':        bar.delta_low,
            'buy_volume':       bar.buy_volume,
            'sell_volume':      bar.sell_volume,
            'volume':           bar.volume,
            'buy_pct':          buy_pct,
            'sell_pct':         sell_pct,
            'tick_count':       bar.tick_count,
            'is_gap':           str(bar.is_gap).lower(),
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
        path       = self._fm.orderflow_path(self._symbol, self._timeframe, bar_date)
        is_new     = not path.exists()
        self._file = open(path, 'a', newline='', encoding='utf-8')
        self._writer = csv.DictWriter(self._file, fieldnames=_OF_COLUMNS)
        if is_new or _file_missing_header(path, list(self._writer.fieldnames)):
            self._writer.writeheader()
        self._current_date = bar_date
        logger.debug('OrderFlowWriter abierto: %s', path)

    def _maybe_flush(self) -> None:
        if self._pending >= self._flush_n:
            self.flush()
        elif time.monotonic() - self._last_flush >= self._flush_s:
            self.flush()


class OrderFlowWriterManager:
    """
    Gestiona un OrderFlowWriter por (symbol, timeframe).
    Se engancha al mismo callback on_bar del TickRouter que el BarWriterManager.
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
        self._writers: dict[tuple[str, str], OrderFlowWriter] = {}

    def write(self, bar: OHLCVBar) -> None:
        # No escribimos barras de gap sin actividad.
        if bar.is_gap:
            return
        key = (bar.symbol, bar.timeframe)
        if key not in self._writers:
            self._writers[key] = OrderFlowWriter(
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
    
