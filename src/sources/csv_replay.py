"""
Fuente de replay desde CSV. Sin dependencias de red ni credenciales.
Usada en tests, backtesting y desarrollo offline.

Formato del CSV (columnas requeridas):
    timestamp, symbol, price, size

Columnas opcionales:
    bid_price, bid_size, ask_price, ask_size, conditions, irregular

timestamp: ISO 8601 con timezone explicita o asumido UTC.
conditions: codigos separados por '|' (ej: 'C|T').
irregular:  'true' | 'false'.

La velocidad de replay es configurable:
    speed=0  →  instantaneo (sin delays) — usar en unit tests
    speed=1  →  tiempo real
    speed=N  →  N veces mas rapido que tiempo real
"""

from __future__ import annotations

import asyncio
import csv
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.contracts import EnrichedTick
from src.sources.base import TickSource, TickSourceConfig

logger = logging.getLogger(__name__)

# Columnas requeridas en el CSV.
_REQUIRED_COLUMNS = {'timestamp', 'symbol', 'price', 'size'}


class CSVReplaySource(TickSource):
    """
    Reproduce ticks desde un archivo CSV con velocidad y pausa controlables.

    speed=0  → instantaneo (sin delays)
    speed>0  → N veces la velocidad real
    pause()  → suspende la emision hasta resume()
    speed setter → cambia la velocidad sin reiniciar
    """

    def __init__(
        self,
        config:       TickSourceConfig,
        path:         str | Path,
        speed:        float = 0.0,
        loop:         bool  = False,
    ) -> None:
        super().__init__(config)
        self._path    = Path(path)
        self._speed   = speed
        self._loop    = loop
        self._paused  = asyncio.Event()
        self._paused.set()   # inicia sin pausa

    # ── Control en tiempo real ────────────────────────────────────────────────

    @property
    def speed(self) -> float:
        return self._speed

    @speed.setter
    def speed(self, value: float) -> None:
        self._speed = max(0.0, float(value))

    def pause(self) -> None:
        self._paused.clear()

    def resume(self) -> None:
        self._paused.set()

    @property
    def is_paused(self) -> bool:
        return not self._paused.is_set()

    # ── API publica ───────────────────────────────────────────────────────────

    async def connect(self) -> None:
        """Inicia el replay. Bloquea hasta que se termina el CSV (o se llama disconnect())."""
        self._running = True
        try:
            await self._run_replay()
        finally:
            self._running = False

    async def disconnect(self) -> None:
        self._running = False

    # ── Implementacion interna ────────────────────────────────────────────────

    async def _run_replay(self) -> None:
        """Loop principal. Itera el CSV una vez, o indefinidamente si loop=True."""
        while True:
            await self._replay_file()
            if not self._loop or not self._running:
                break

    async def _replay_file(self) -> None:
        """Lee el CSV de principio a fin y emite ticks."""
        prev_ts: Optional[datetime] = None

        with open(self._path, newline='', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)

            # Validamos que esten las columnas minimas.
            if reader.fieldnames is None:
                logger.error('CSV vacio o sin header: %s', self._path)
                return
            missing = _REQUIRED_COLUMNS - set(reader.fieldnames)
            if missing:
                raise ValueError(
                    f'CSV {self._path} le faltan columnas: {missing}'
                )

            for row in reader:
                if not self._running:
                    return

                tick = _parse_row(row)
                if tick is None:
                    continue

                # Filtramos por simbolo si la config lo especifica.
                if self.config.symbols and tick.symbol not in self.config.symbols:
                    continue

                # Respetamos la pausa si esta activa.
                await self._paused.wait()

                # Simulamos el paso del tiempo si speed > 0.
                if self._speed > 0 and prev_ts is not None:
                    delta_secs = (tick.timestamp - prev_ts).total_seconds()
                    if delta_secs > 0:
                        await asyncio.sleep(delta_secs / self._speed)

                prev_ts = tick.timestamp
                self._emit(tick)


# ── Funcion de parseo (nivel modulo, sin estado) ─────────────────────────────

def _parse_row(row: dict[str, str]) -> Optional[EnrichedTick]:
    """
    Convierte una fila del CSV a EnrichedTick.
    Retorna None si la fila es invalida (la logea como warning).
    """
    try:
        ts_raw = row['timestamp'].strip()
        ts     = datetime.fromisoformat(ts_raw)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        else:
            ts = ts.astimezone(timezone.utc)

        symbol = row['symbol'].strip().upper()
        price  = float(row['price'])
        size   = float(row['size'])

        # Columnas opcionales — None si no existen o estan vacias.
        bid_price = _opt_float(row, 'bid_price')
        bid_size  = _opt_float(row, 'bid_size')
        ask_price = _opt_float(row, 'ask_price')
        ask_size  = _opt_float(row, 'ask_size')

        conds_raw  = row.get('conditions', '').strip()
        conditions = tuple(c.strip() for c in conds_raw.split('|') if c.strip())

        irregular  = row.get('irregular', 'false').strip().lower() == 'true'

        # aggressor_side opcional — permite fixtures con side ya asignado.
        side_raw = row.get('aggressor_side', 'unknown').strip().lower()
        if side_raw not in ('buy', 'sell', 'unknown'):
            side_raw = 'unknown'
        conf_raw = row.get('aggressor_confidence', 'unknown').strip().lower()
        if conf_raw not in ('quote', 'tick', 'unknown'):
            conf_raw = 'unknown'

        return EnrichedTick(
            symbol=symbol,
            price=price,
            size=size,
            timestamp=ts,
            source='csv',
            aggressor_side=side_raw,        # type: ignore[arg-type]
            aggressor_confidence=conf_raw,  # type: ignore[arg-type]
            bid_price=bid_price,
            bid_size=bid_size,
            ask_price=ask_price,
            ask_size=ask_size,
            conditions=conditions,
            irregular=irregular,
        )

    except (KeyError, ValueError) as exc:
        logger.warning('Fila invalida en CSV (ignorada): %s — %s', row, exc)
        return None


def _opt_float(row: dict[str, str], key: str) -> Optional[float]:
    """Lee un float opcional de una fila. Retorna None si no existe o esta vacio."""
    val = row.get(key, '').strip()
    return float(val) if val else None

