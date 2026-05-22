"""
Agregacion de ticks en barras OHLCV para un (symbol, timeframe) dado.
Cada instancia de BarBuilder es independiente y no comparte estado.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from ..contracts import TIMEFRAME_SECONDS, EnrichedTick, OHLCVBar

logger = logging.getLogger(__name__)


@dataclasses.dataclass
class _PartialBar:
    """
    Barra en curso, aun no cerrada.
    Se actualiza con cada tick valido del periodo.
    Mutable — es un objeto interno de BarBuilder, no forma parte del contrato.
    """
    symbol:       str
    timeframe:    str
    period_start: datetime
    period_end:   datetime
    source:       str

    open:   float | None = None
    high:   float | None = None
    low:    float | None = None
    close:  float | None = None
    volume: float = 0.0

    buy_volume:  float = 0.0
    sell_volume: float = 0.0

    # Delta running intra-barra para calcular delta_high y delta_low.
    _running_delta: float = dataclasses.field(default=0.0, repr=False)
    delta_high:     float = 0.0
    delta_low:      float = 0.0

    tick_count: int = 0

    def update(self, tick: EnrichedTick) -> None:
        """Incorpora un tick a la barra en curso."""
        if self.open is None:
            self.open = tick.price
            self.high = tick.price
            self.low  = tick.price
        else:
            assert self.high is not None and self.low is not None
            self.high = max(self.high, tick.price)
            self.low  = min(self.low,  tick.price)

        self.close  = tick.price
        self.volume += tick.size

        if tick.aggressor_side == 'buy':
            self.buy_volume    += tick.size
            self._running_delta += tick.size
        elif tick.aggressor_side == 'sell':
            self.sell_volume    += tick.size
            self._running_delta -= tick.size

        self.delta_high = max(self.delta_high, self._running_delta)
        self.delta_low  = min(self.delta_low,  self._running_delta)

        self.tick_count += 1
        self.source = tick.source

    def has_data(self) -> bool:
        return self.open is not None

    def to_ohlcv(self, cumulative_delta: float,
                 prev_close: float | None = None,
                 is_gap: bool = False) -> OHLCVBar | None:
        """
        Construye la OHLCVBar cerrada.
        Si la barra no tiene ticks y no hay prev_close, retorna None.
        """
        if self.has_data():
            assert self.open is not None
            assert self.high is not None
            assert self.low  is not None
            assert self.close is not None
            return OHLCVBar(
                symbol=self.symbol,
                timeframe=self.timeframe,
                timestamp=self.period_end,
                open=self.open,
                high=self.high,
                low=self.low,
                close=self.close,
                volume=self.volume,
                buy_volume=self.buy_volume,
                sell_volume=self.sell_volume,
                delta=self.buy_volume - self.sell_volume,
                cumulative_delta=cumulative_delta,
                delta_high=self.delta_high,
                delta_low=self.delta_low,
                tick_count=self.tick_count,
                is_gap=False,
                source=self.source,
            )

        if prev_close is not None:
            # Barra de gap: el precio no se movio en todo el periodo.
            return OHLCVBar(
                symbol=self.symbol,
                timeframe=self.timeframe,
                timestamp=self.period_end,
                open=prev_close,
                high=prev_close,
                low=prev_close,
                close=prev_close,
                volume=0.0,
                buy_volume=0.0,
                sell_volume=0.0,
                delta=0.0,
                cumulative_delta=cumulative_delta,
                delta_high=0.0,
                delta_low=0.0,
                tick_count=0,
                is_gap=True,
                source=self.source,
            )

        return None


class BarBuilder:
    """
    Agrega EnrichedTick en OHLCVBar para un (symbol, timeframe) especifico.
    Una instancia por (symbol, timeframe).

    Cuando cierra un periodo emite la barra via el callback on_bar.
    El cierre puede ser disparado por:
      - Un tick que pertenece a un periodo posterior.
      - Un heartbeat del BarClock (via metodo heartbeat()).
    """

    def __init__(
        self,
        symbol:    str,
        timeframe: str,
        on_bar:    Callable[[OHLCVBar], None],
        fill_gaps: bool = True,
        source:    str  = 'unknown',
    ) -> None:
        self.symbol    = symbol
        self.timeframe = timeframe
        self._on_bar   = on_bar
        self._fill_gaps = fill_gaps
        self._source   = source
        self._tf_secs  = TIMEFRAME_SECONDS[timeframe]

        self._current:    _PartialBar | None = None
        self._prev_close: float | None       = None

        # cumulative_delta es gestionado externamente (por DeltaTracker via TickRouter).
        # BarBuilder lo recibe en cada cierre para incorporarlo a la OHLCVBar.
        # Default 0.0 hasta que TickRouter lo actualice.
        self._get_cumulative: Callable[[], float] = lambda: 0.0

    def set_cumulative_delta_provider(self, fn: Callable[[], float]) -> None:
        """
        Registra una funcion que retorna el cumulative_delta actual.
        Llamada por TickRouter al construir el builder.
        """
        self._get_cumulative = fn

    # ─── API publica ─────────────────────────────────────────────────────────

    def update(self, tick: EnrichedTick) -> None:
        """
        Procesa un tick. Si el tick pertenece a un periodo nuevo,
        cierra la barra actual (y emite gaps si corresponde) y abre una nueva.
        """
        start, end = self._period_for(tick.timestamp)

        if self._current is None:
            self._current = _PartialBar(
                symbol=self.symbol, timeframe=self.timeframe,
                period_start=start, period_end=end, source=tick.source,
            )

        elif tick.timestamp >= self._current.period_end:
            self._close_current()
            self._fill_gap_periods(self._current.period_end if self._current else end, start)
            self._current = _PartialBar(
                symbol=self.symbol, timeframe=self.timeframe,
                period_start=start, period_end=end, source=tick.source,
            )

        self._current.update(tick)

    def heartbeat(self, now: datetime) -> None:
        """
        Llamado por BarClock periodicamente.
        Cierra la barra actual si el periodo ya vencio, aunque no haya ticks nuevos.
        """
        if self._current is not None and now >= self._current.period_end:
            self._close_current()
            next_start = self._current.period_end
            next_end   = next_start + timedelta(seconds=self._tf_secs)
            self._current = _PartialBar(
                symbol=self.symbol, timeframe=self.timeframe,
                period_start=next_start, period_end=next_end, source=self._source,
            )

    # ─── Helpers privados ─────────────────────────────────────────────────────

    def _period_for(self, ts: datetime) -> tuple[datetime, datetime]:
        """
        Calcula (inicio, fin) del periodo que contiene a ts.
        Los periodos se alinean al epoch UTC — no al primer tick recibido.
        Ejemplo 5m: 14:00, 14:05, 14:10, ...
        """
        epoch      = datetime(1970, 1, 1, tzinfo=timezone.utc)
        total_secs = int((ts - epoch).total_seconds())
        start_secs = (total_secs // self._tf_secs) * self._tf_secs
        start = datetime.fromtimestamp(start_secs, tz=timezone.utc)
        end   = start + timedelta(seconds=self._tf_secs)
        return start, end

    def _close_current(self) -> None:
        """Cierra la barra actual y emite via callback."""
        if self._current is None:
            return

        cumulative = self._get_cumulative()
        bar = self._current.to_ohlcv(
            cumulative_delta=cumulative,
            prev_close=self._prev_close,
            is_gap=not self._current.has_data(),
        )

        if bar is not None:
            self._prev_close = bar.close
            self._on_bar(bar)

    def _fill_gap_periods(self, gap_start: datetime, target_start: datetime) -> None:
        """
        Emite barras de gap para cada periodo entre gap_start y target_start.
        Solo se ejecuta si fill_gaps=True y hay un cierre de referencia.
        """
        if not self._fill_gaps or self._prev_close is None:
            return

        cursor = gap_start
        while cursor + timedelta(seconds=self._tf_secs) <= target_start:
            gap_end = cursor + timedelta(seconds=self._tf_secs)
            gap_bar = OHLCVBar(
                symbol=self.symbol,
                timeframe=self.timeframe,
                timestamp=gap_end,
                open=self._prev_close,
                high=self._prev_close,
                low=self._prev_close,
                close=self._prev_close,
                volume=0.0,
                buy_volume=0.0,
                sell_volume=0.0,
                delta=0.0,
                cumulative_delta=self._get_cumulative(),
                delta_high=0.0,
                delta_low=0.0,
                tick_count=0,
                is_gap=True,
                source=self._source,
            )
            self._on_bar(gap_bar)
            cursor = gap_end

