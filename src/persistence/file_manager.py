"""
Gestion de la estructura de directorios del area de datos del MDS.

Estructura generada:
    data/
        ticks/    SYMBOL/    YYYY-MM-DD.csv
        bars/     SYMBOL/TF/ YYYY-MM-DD.csv
        orderflow/SYMBOL/TF/ YYYY-MM-DD.csv
        footprint/SYMBOL/TF/ YYYY-MM-DD.csv

Todos los paths se basan en la fecha UTC del dato.
Los directorios se crean al vuelo — nunca se asume que existen.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


class FileManager:
    """
    Genera y crea paths de archivo para los CSV de persistencia.
    Unico lugar donde se define la estructura de directorios del area de datos.
    """

    def __init__(self, base_path: str | Path = 'data') -> None:
        self._base = Path(base_path)

    # ── Paths publicos ────────────────────────────────────────────────────────

    def tick_path(self, symbol: str, dt: date | datetime) -> Path:
        """data/ticks/SYMBOL/YYYY-MM-DD.csv"""
        return self._daily(self._base / 'ticks' / symbol, dt)

    def bar_path(self, symbol: str, tf: str, dt: date | datetime) -> Path:
        """data/bars/SYMBOL/TF/YYYY-MM-DD.csv"""
        return self._daily(self._base / 'bars' / symbol / tf, dt)

    def orderflow_path(self, symbol: str, tf: str, dt: date | datetime) -> Path:
        """data/orderflow/SYMBOL/TF/YYYY-MM-DD.csv"""
        return self._daily(self._base / 'orderflow' / symbol / tf, dt)

    def footprint_path(self, symbol: str, tf: str, dt: date | datetime) -> Path:
        """data/footprint/SYMBOL/TF/YYYY-MM-DD.csv"""
        return self._daily(self._base / 'footprint' / symbol / tf, dt)

    # ── Helpers internos ──────────────────────────────────────────────────────

    def _daily(self, directory: Path, dt: date | datetime) -> Path:
        """
        Construye el path diario y crea el directorio si no existe.
        Usa la fecha UTC del dato para la rotacion.
        """
        d = dt.date() if isinstance(dt, datetime) else dt
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f'{d}.csv'

    @staticmethod
    def utc_date(ts: datetime) -> date:
        """Retorna la fecha UTC de un timestamp. Normaliza timestamps sin tz."""
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc).date()
    
