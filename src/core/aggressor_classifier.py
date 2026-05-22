"""
Clasificacion del aggressor side de cada tick usando el algoritmo Lee-Ready.
Lee & Ready (1991) es el estandar de la industria cuando el dato de aggressor
no esta disponible directamente en el feed.
"""

from __future__ import annotations

import dataclasses
import logging

from ..contracts import AggressorConfidence, AggressorSide, EnrichedTick

logger = logging.getLogger(__name__)


class AggressorClassifier:
    """
    Clasifica ticks como 'buy', 'sell' o 'unknown' usando Lee-Ready.

    Algoritmo:
      1. Si price >= best_ask  → buy,  confianza 'quote'
      2. Si price <= best_bid  → sell, confianza 'quote'
      3. Si dentro del spread  → tick rule (comparar con precio anterior)
         3a. price > prev      → buy,  confianza 'tick'
         3b. price < prev      → sell, confianza 'tick'
         3c. price == prev     → heredar la ultima clasificacion, confianza 'tick'
      4. Sin bid/ask disponible → tick rule puro (igual que 3a-3c)
      5. Sin precio previo ni bid/ask → 'unknown'

    Una instancia es compartida por todos los simbolos del sistema.
    El estado (prev_price, last_side) se mantiene por simbolo.
    """

    def __init__(self) -> None:
        # Precio del ultimo tick por simbolo.
        self._prev_price: dict[str, float] = {}
        # Ultima clasificacion exitosa por simbolo (para el caso precio == prev).
        self._last_side: dict[str, AggressorSide] = {}

    def classify(self, tick: EnrichedTick) -> EnrichedTick:
        """
        Retorna una copia del tick con aggressor_side y aggressor_confidence
        asignados. No modifica el tick original (frozen dataclass).

        Si el tick ya viene clasificado (aggressor_side != 'unknown' y
        aggressor_confidence != 'unknown'), lo preservamos — esto permite
        que los ticks del CSV replay conserven la clasificacion original.
        """
        # Preservar clasificacion si ya viene del CSV o de otra fuente confiable.
        if (tick.aggressor_side != 'unknown'
                and tick.aggressor_confidence != 'unknown'):
            self._prev_price[tick.symbol] = tick.price
            self._last_side[tick.symbol] = tick.aggressor_side
            return tick

        side, confidence = self._resolve(tick)
        self._prev_price[tick.symbol] = tick.price
        if side != 'unknown':
            self._last_side[tick.symbol] = side

        return dataclasses.replace(
            tick,
            aggressor_side=side,
            aggressor_confidence=confidence,
        )

    def reset(self, symbol: str) -> None:
        """Limpia el estado de un simbolo (ej: al inicio de sesion)."""
        self._prev_price.pop(symbol, None)
        self._last_side.pop(symbol, None)

    # ─── Logica privada ───────────────────────────────────────────────────────

    def _resolve(self, tick: EnrichedTick) -> tuple[AggressorSide, AggressorConfidence]:
        bid = tick.bid_price
        ask = tick.ask_price
        price = tick.price

        # Paso 1-2: clasificacion por comparacion con el spread.
        if bid is not None and ask is not None:
            spread = ask - bid
            if spread <= 0:
                # Spread cero o negativo: bid/ask no son confiables en este tick.
                # Usamos tick rule como fallback.
                return self._tick_rule(tick.symbol, price), 'tick'
            if price >= ask:
                return 'buy', 'quote'
            if price <= bid:
                return 'sell', 'quote'
            # Dentro del spread → tick rule.
            return self._tick_rule(tick.symbol, price), 'tick'

        # Sin bid/ask disponible → tick rule puro.
        return self._tick_rule(tick.symbol, price), 'tick'

    def _tick_rule(self, symbol: str, price: float) -> AggressorSide:
        """
        Clasifica por comparacion con el precio del tick anterior.
        En empate (mismo precio), hereda la ultima clasificacion exitosa.
        """
        prev = self._prev_price.get(symbol)

        if prev is None:
            return 'unknown'

        if price > prev:
            return 'buy'

        if price < prev:
            return 'sell'

        # Mismo precio: heredamos la ultima clasificacion conocida.
        return self._last_side.get(symbol, 'unknown')
