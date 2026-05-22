"""
Filtrado de ticks antes de que entren al pipeline de agregacion.
Un tick invalido nunca debe llegar al BarBuilder ni al AggressorClassifier.
"""

from __future__ import annotations

import logging
from datetime import time, timezone

from ..contracts import IRREGULAR_CONDITIONS, EnrichedTick

logger = logging.getLogger(__name__)


class TickFilter:
    """
    Aplica una serie de criterios de validez a cada tick.
    Los ticks que no pasan son descartados silenciosamente (solo se loguean en DEBUG).

    Criterios de descarte:
      1. tick.irregular == True
      2. Alguna condicion del tick esta en el conjunto de irregulares
      3. precio <= min_price
      4. size <= min_size
      5. Timestamp fuera del horario de mercado (si market_hours_filter=True)
    """

    def __init__(
        self,
        extra_irregular:      frozenset[str] = frozenset(),
        min_price:            float = 0.01,
        min_size:             float = 0.0,
        market_hours_filter:  bool  = False,
        market_open:          time  = time(11, 0),   # ART — [VERIFICAR ETRADE-AR]
        market_close:         time  = time(17, 0),   # ART — [VERIFICAR ETRADE-AR]
        market_tz:            str   = 'America/Argentina/Buenos_Aires',
    ) -> None:
        self._irregular       = IRREGULAR_CONDITIONS | extra_irregular
        self._min_price       = min_price
        self._min_size        = min_size
        self._mh_filter       = market_hours_filter
        self._market_open     = market_open
        self._market_close    = market_close
        self._market_tz       = market_tz

    # ─── API publica ─────────────────────────────────────────────────────────

    def is_valid(self, tick: EnrichedTick) -> bool:
        """True si el tick debe ingresar al pipeline."""
        if tick.irregular:
            logger.debug('tick descartado: irregular=True %s', tick.symbol)
            return False

        if any(c in self._irregular for c in tick.conditions):
            logger.debug('tick descartado: condicion irregular %s %s', tick.conditions, tick.symbol)
            return False

        if tick.price < self._min_price:
            logger.debug('tick descartado: precio %.4f < min %.4f', tick.price, self._min_price)
            return False

        # Filtramos size <= 0 siempre, independientemente de min_size.
        if tick.size <= 0.0:
            logger.debug('tick descartado: size %.2f <= 0', tick.size)
            return False

        if self._min_size > 0.0 and tick.size < self._min_size:
            logger.debug('tick descartado: size %.2f < min %.2f', tick.size, self._min_size)
            return False

        if self._mh_filter and not self._within_market_hours(tick):
            logger.debug('tick descartado: fuera de horario %s', tick.timestamp)
            return False

        return True

    def filter(self, tick: EnrichedTick) -> EnrichedTick | None:
        """Retorna el tick si es valido, None si debe descartarse."""
        return tick if self.is_valid(tick) else None

    # ─── Helpers privados ─────────────────────────────────────────────────────

    def _within_market_hours(self, tick: EnrichedTick) -> bool:
        """Verifica si el timestamp del tick cae dentro del horario de mercado."""
        import pytz
        tz  = pytz.timezone(self._market_tz)
        local_dt = tick.timestamp.astimezone(tz)
        local_t  = local_dt.time()
        return self._market_open <= local_t < self._market_close

