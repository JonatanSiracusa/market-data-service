"""
Punto central de distribucion y orquestacion del pipeline de datos.
Recibe EnrichedTick de las fuentes y coordina todos los componentes del nucleo.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from datetime import date, datetime, timezone

from ..contracts import BookSnapshot, EnrichedTick, FootprintBar, OHLCVBar
from .aggressor_classifier import AggressorClassifier
from .bar_builder import BarBuilder
from .bar_cache import BarCache
from .bar_clock import BarClock
from .book_manager import BookManager
from .delta_tracker import DeltaTracker
from .footprint_builder import FootprintBuilder
from .tick_filter import TickFilter

logger = logging.getLogger(__name__)

_BarCallback       = Callable[[OHLCVBar], None]
_FootprintCallback = Callable[[FootprintBar], None]
_BookCallback      = Callable[[BookSnapshot], None]
_TickCallback      = Callable[[EnrichedTick], None]


class TickRouter:
    """
    Orquesta el pipeline completo para cada tick entrante:

      EnrichedTick
        → TickFilter
        → AggressorClassifier
        → BookManager  (emite BookSnapshot si el book cambio)
        → BarBuilder   (por cada timeframe del simbolo)
        → FootprintBuilder (por cada timeframe del simbolo)

    Al cerrar una barra:
      → DeltaTracker  (actualiza cumulative_delta)
      → FootprintBuilder.close()
      → callbacks externos (WebSocketManager, CSVWriter, etc.)
    """

    def __init__(
        self,
        bar_cache:  BarCache,
        bar_clock:  BarClock,
        fill_gaps:  bool  = True,
        imbalance_threshold: float = 3.0,
    ) -> None:
        self._cache    = bar_cache
        self._clock    = bar_clock
        self._fill_gaps = fill_gaps
        self._imbalance_threshold = imbalance_threshold

        self._filter     = TickFilter()
        self._classifier = AggressorClassifier()
        self._delta      = DeltaTracker()
        self._book       = BookManager()

        # {symbol: {timeframe: BarBuilder}}
        self._bars: dict[str, dict[str, BarBuilder]] = {}
        # {symbol: {timeframe: FootprintBuilder}}
        self._fps:  dict[str, dict[str, FootprintBuilder]] = {}

        # Fecha del ultimo tick por simbolo — para detectar inicio de sesion.
        self._last_date: dict[str, date] = {}

        # Callbacks externos registrados por el WebSocketManager / CSVWriter.
        self._on_bar_cbs:  list[_BarCallback]       = []
        self._on_fp_cbs:   list[_FootprintCallback] = []
        self._on_book_cbs: list[_BookCallback]      = []
        self._on_tick_cbs: list[_TickCallback]      = []

    # ─── Registro de simbolos ─────────────────────────────────────────────────

    def subscribe_symbol(
        self,
        symbol:    str,
        timeframes: list[str],
        tick_size: float = 0.01,
        of_levels: list[str] | None = None,
    ) -> None:
        """
        Crea los BarBuilder y FootprintBuilder para un simbolo.
        Registra los heartbeats en el BarClock.
        of_levels indica que niveles de order flow construir: ['A','B','C','D'].
        Si of_levels es None se construyen todos.
        """
        active_levels = set(of_levels or ['A', 'B', 'C', 'D'])

        if symbol not in self._bars:
            self._bars[symbol] = {}
        if symbol not in self._fps:
            self._fps[symbol] = {}

        for tf in timeframes:
            if tf in self._bars[symbol]:
                continue  # ya suscrito

            builder = BarBuilder(
                symbol=symbol,
                timeframe=tf,
                on_bar=lambda bar, s=symbol, t=tf: self._on_bar_closed(s, t, bar),
                fill_gaps=self._fill_gaps,
            )

            self._bars[symbol][tf] = builder
            self._clock.register(builder.heartbeat)

            if 'B' in active_levels:
                self._fps[symbol][tf] = FootprintBuilder(
                    symbol=symbol,
                    timeframe=tf,
                    tick_size=tick_size,
                    imbalance_threshold=self._imbalance_threshold,
                )

            logger.info('Suscripto: %s/%s (tick_size=%.4f)', symbol, tf, tick_size)

    # ─── Registro de callbacks ────────────────────────────────────────────────

    def on_bar(self,  cb: _BarCallback)       -> None: self._on_bar_cbs.append(cb)
    def on_footprint(self, cb: _FootprintCallback) -> None: self._on_fp_cbs.append(cb)
    def on_book(self, cb: _BookCallback)      -> None: self._on_book_cbs.append(cb)
    def on_tick(self, cb: _TickCallback)      -> None: self._on_tick_cbs.append(cb)

    # ─── Procesamiento de ticks ───────────────────────────────────────────────

    def route(self, tick: EnrichedTick) -> None:
        """
        Punto de entrada de cada tick.
        Aplica el pipeline completo: filtro → clasificacion → distribucion.
        """
        # 1. Filtro.
        filtered = self._filter.filter(tick)
        if filtered is None:
            return

        # 2. Detectar inicio de nueva sesion (fecha cambio en UTC).
        self._check_session_rollover(filtered)

        # 3. Clasificar aggressor side.
        classified = self._classifier.classify(filtered)

        # 4. Actualizar book L2 si hay datos de bid/ask.
        if classified.bid_price is not None:
            snap = self._book.update_from_tick(classified)
            if snap:
                self._emit_book(snap)

        # 5. Emitir tick crudo a los suscriptores de ticks.
        self._emit_tick(classified)

        # 6. Distribuir a los BarBuilders y FootprintBuilders del simbolo.
        # IMPORTANTE: el DeltaTracker se actualiza DESPUES de los builders.
        # Si un builder cierra una barra al detectar cambio de periodo,
        # lee el cum_delta SIN incluir el tick que disparo el cierre.
        # Esto garantiza que cum_delta de la barra = suma de deltas de sus ticks.
        sym_bars = self._bars.get(classified.symbol, {})
        sym_fps  = self._fps.get(classified.symbol, {})

        for tf, builder in sym_bars.items():
            builder.update(classified)

        for tf, fp_builder in sym_fps.items():
            fp_builder.update(classified)

        # 7. Actualizar DeltaTracker con el delta de este tick.
        if classified.aggressor_side == 'buy':
            self._delta.update(classified.symbol, classified.size)
        elif classified.aggressor_side == 'sell':
            self._delta.update(classified.symbol, -classified.size)

    # ─── Utilidad para testing y BarClock manual ─────────────────────────────

    def heartbeat_all(self, now: datetime) -> None:
        """
        Llama a heartbeat() en todos los BarBuilders activos.
        Usado por BarClock y en tests para cerrar barras sin necesitar un tick.
        """
        for sym_builders in self._bars.values():
            for builder in sym_builders.values():
                builder.heartbeat(now)

    # ─── Manejo de cierre de barra ────────────────────────────────────────────

    def _on_bar_closed(self, symbol: str, tf: str, bar: OHLCVBar) -> None:
        """
        Callback interno: llamado por BarBuilder cuando cierra una barra.
        Lee el cumulative_delta actual (ya calculado tick a tick) y
        emite todos los mensajes derivados.
        """
        # Leer cumulative_delta — ya fue actualizado tick a tick en route().
        # NO llamar _delta.update() aqui: todos los timeframes comparten
        # el mismo DeltaTracker y duplicaria el acumulado.
        current_cumulative = self._delta.current(symbol)
        bar = dataclasses.replace(bar, cumulative_delta=current_cumulative)

        # Guardar en cache.
        self._cache.push(bar)

        # Emitir la barra.
        self._emit_bar(bar)

        # Cerrar el footprint correspondiente y emitirlo.
        fp_builder = self._fps.get(symbol, {}).get(tf)
        if fp_builder is not None:
            fp_bar = fp_builder.close(bar.timestamp)
            self._emit_footprint(fp_bar)

    # ─── Deteccion de sesion ──────────────────────────────────────────────────

    def _check_session_rollover(self, tick: EnrichedTick) -> None:
        """
        Detecta si el tick pertenece a una nueva sesion (fecha diferente en UTC).
        Si es asi, resetea el DeltaTracker para ese simbolo.
        """
        tick_date = tick.timestamp.date()
        last_date = self._last_date.get(tick.symbol)

        if last_date is not None and tick_date != last_date:
            logger.info('Rollover de sesion para %s: %s → %s', tick.symbol, last_date, tick_date)
            self._delta.reset_session(tick.symbol)
            self._classifier.reset(tick.symbol)

        self._last_date[tick.symbol] = tick_date

    # ─── Emision de callbacks ─────────────────────────────────────────────────

    def _emit_bar(self, bar: OHLCVBar) -> None:
        for cb in self._on_bar_cbs:
            try:
                cb(bar)
            except Exception:
                logger.exception('Error en callback on_bar')

    def _emit_footprint(self, fp: FootprintBar) -> None:
        for cb in self._on_fp_cbs:
            try:
                cb(fp)
            except Exception:
                logger.exception('Error en callback on_footprint')

    def _emit_book(self, snap: BookSnapshot) -> None:
        for cb in self._on_book_cbs:
            try:
                cb(snap)
            except Exception:
                logger.exception('Error en callback on_book')

    def _emit_tick(self, tick: EnrichedTick) -> None:
        for cb in self._on_tick_cbs:
            try:
                cb(tick)
            except Exception:
                logger.exception('Error en callback on_tick')

