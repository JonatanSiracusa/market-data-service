"""
Escritor de footprint bars en CSV con rotacion diaria.

Escribe FootprintBar en data/footprint/SYMBOL/TF/YYYY-MM-DD.csv.
Un registro por nivel de precio por barra — el footprint completo
queda normalizado en forma de tabla.

Formato del CSV:
    timestamp, symbol, timeframe, price, buy_volume, sell_volume, delta

Cada barra genera N filas (una por nivel de precio con actividad).
Para reconstruir el footprint de una barra se filtra por timestamp.
"""

from __future__ import annotations

import csv
import logging
import time
from datetime import date
from typing import Optional, TextIO

from src.contracts import FootprintBar
from src.persistence.file_manager import FileManager

logger = logging.getLogger(__name__)

_FOOTPRINT_COLUMNS = [
    'timestamp', 'symbol', 'timeframe',
    'price', 'buy_volume', 'sell_volume', 'delta',
    'tick_size',
]


def _file_missing_header(path, expected_columns: list) -> bool:
    """Retorna True si el archivo no tiene header valido."""
    try:
        with open(path, newline='', encoding='utf-8-sig') as f:
            first_line = f.readline().strip()
        return not first_line or expected_columns[0] not in first_line
    except Exception:
        return False


class FootprintWriter:
    """
    Escribe FootprintBar en CSV. Un writer por (symbol, timeframe).
    Cada nivel de precio es una fila — el footprint queda normalizado.
    """

    def __init__(
        self,
        symbol:        str,
        timeframe:     str,
        file_manager:  FileManager,
        flush_every_n: int   = 200,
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

    def write(self, fb: FootprintBar) -> None:
        """
        Escribe todos los niveles del footprint.
        Cada nivel es una fila. Las barras sin niveles se omiten.
        """
        if not fb.levels:
            return

        bar_date = FileManager.utc_date(fb.timestamp)
        self._ensure_file(bar_date)

        ts = fb.timestamp.isoformat()
        for lvl in fb.levels:
            self._writer.writerow({
                'timestamp':   ts,
                'symbol':      fb.symbol,
                'timeframe':   fb.timeframe,
                'price':       lvl.price,
                'buy_volume':  lvl.buy_volume,
                'sell_volume': lvl.sell_volume,
                'delta':       lvl.delta,
                'tick_size':   fb.tick_size,
            })
            self._rows_written += 1
            self._pending      += 1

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
        path       = self._fm.footprint_path(self._symbol, self._timeframe, bar_date)
        is_new     = not path.exists()
        self._file = open(path, 'a', newline='', encoding='utf-8')
        self._writer = csv.DictWriter(self._file, fieldnames=_FOOTPRINT_COLUMNS)
        if is_new or _file_missing_header(path, list(self._writer.fieldnames)):
            self._writer.writeheader()
        self._current_date = bar_date
        logger.debug('FootprintWriter abierto: %s', path)

    def _maybe_flush(self) -> None:
        if self._pending >= self._flush_n:
            self.flush()
        elif time.monotonic() - self._last_flush >= self._flush_s:
            self.flush()


class FootprintWriterManager:
    """
    Gestiona un FootprintWriter por (symbol, timeframe).
    Se engancha al callback on_footprint del TickRouter.
    """

    def __init__(
        self,
        file_manager:  FileManager,
        flush_every_n: int   = 200,
        flush_every_s: float = 10.0,
    ) -> None:
        self._fm      = file_manager
        self._flush_n = flush_every_n
        self._flush_s = flush_every_s
        self._writers: dict[tuple[str, str], FootprintWriter] = {}

    def write(self, fb: FootprintBar) -> None:
        """Llamado por on_footprint del TickRouter."""
        key = (fb.symbol, fb.timeframe)
        if key not in self._writers:
            self._writers[key] = FootprintWriter(
                symbol=fb.symbol,
                timeframe=fb.timeframe,
                file_manager=self._fm,
                flush_every_n=self._flush_n,
                flush_every_s=self._flush_s,
            )
        self._writers[key].write(fb)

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

