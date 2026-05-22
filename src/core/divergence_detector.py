"""
Detector de divergencias entre precio y cumulative delta.

Opera sobre una ventana deslizante de barras (no sobre ticks individuales).
Detecta dos tipos de divergencias clasicas del order flow:

DIVERGENCIA REGULAR (señal de debilitamiento de la tendencia)
    - Alcista: precio sube a nuevo maximo, cum_delta NO lo acompaña.
      El mercado sube "sin conviccion compradora" → posible techo.
    - Bajista: precio baja a nuevo minimo, cum_delta NO lo acompaña.
      El mercado baja "sin conviccion vendedora" → posible piso.

DIVERGENCIA OCULTA (señal de continuacion de la tendencia)
    - Alcista: cum_delta sube a nuevo maximo, precio NO lo acompaña.
      Los compradores siguen acumulando aunque el precio no avanza → continuacion.
    - Bajista: cum_delta baja a nuevo minimo, precio NO lo acompaña.
      Los vendedores siguen presionando aunque el precio no cae → continuacion.

Uso tipico: registrar cada barra con update() y consultar check() al final.
El DivergenceDetector NO emite eventos — retorna resultados al consultarlo.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from ..contracts import OHLCVBar

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Divergence:
    """Divergencia detectada entre precio y cumulative delta."""

    type:        str        # 'regular' | 'hidden'
    direction:   str        # 'bullish' | 'bearish'
    bar_a:       OHLCVBar   # primera barra del par (la mas antigua)
    bar_b:       OHLCVBar   # segunda barra del par (la mas reciente)

    # Descripcion legible
    detail:      str

    @property
    def symbol(self) -> str:
        return self.bar_b.symbol

    @property
    def timeframe(self) -> str:
        return self.bar_b.timeframe

    @property
    def timestamp(self) -> datetime:
        return self.bar_b.timestamp

    def to_dict(self) -> dict:
        return {
            'type':        self.type,
            'direction':   self.direction,
            'symbol':      self.symbol,
            'timeframe':   self.timeframe,
            'timestamp':   self.timestamp.isoformat(),
            'price_a':     self.bar_a.close,
            'price_b':     self.bar_b.close,
            'cum_delta_a': self.bar_a.cumulative_delta,
            'cum_delta_b': self.bar_b.cumulative_delta,
            'detail':      self.detail,
        }

    def __str__(self) -> str:
        return (
            f'DIV {self.type.upper()} {self.direction.upper()} '
            f'{self.symbol}/{self.timeframe} '
            f'{self.timestamp.strftime("%H:%M")} — {self.detail}'
        )


class DivergenceDetector:
    """
    Detecta divergencias precio/delta sobre una ventana deslizante de barras.

    Un DivergenceDetector por (symbol, timeframe). Se alimenta con OHLCVBar
    via update() y se consulta con check() o check_all().

    Parametros de sensibilidad:
        window:          cuantas barras atras buscar pares para comparar.
        min_price_move:  movimiento minimo de precio para considerar un "nuevo extremo".
                         Evita divergencias falsas por ruido.
        min_delta_move:  movimiento minimo de cumulative_delta para un "nuevo extremo".
    """

    def __init__(
        self,
        symbol:         str,
        timeframe:      str,
        window:         int   = 10,
        min_price_move: float = 0.0,
        min_delta_move: float = 0.0,
    ) -> None:
        self.symbol    = symbol
        self.timeframe = timeframe
        self._window   = window
        self._min_price = min_price_move
        self._min_delta = min_delta_move
        self._bars: deque[OHLCVBar] = deque(maxlen=window)

    # ── API publica ───────────────────────────────────────────────────────────

    def update(self, bar: OHLCVBar) -> None:
        """Agrega una barra a la ventana. Descartar barras de gap."""
        if bar.is_gap:
            return
        self._bars.append(bar)

    def check(self) -> list[Divergence]:
        """
        Analiza la ventana actual y retorna todas las divergencias detectadas.
        Compara la ultima barra contra todas las anteriores en la ventana.
        """
        if len(self._bars) < 2:
            return []

        result  = []
        current = self._bars[-1]

        for older in list(self._bars)[:-1]:
            divs = self._compare(older, current)
            result.extend(divs)

        return result

    def check_last_pair(self) -> list[Divergence]:
        """
        Compara solo las dos ultimas barras.
        Mas rapido que check() — util para alertas en tiempo real.
        """
        if len(self._bars) < 2:
            return []
        return self._compare(self._bars[-2], self._bars[-1])

    def reset(self) -> None:
        """Limpia la ventana. Llamar al inicio de cada sesion."""
        self._bars.clear()

    @property
    def bar_count(self) -> int:
        return len(self._bars)

    # ── Comparacion de par de barras ──────────────────────────────────────────

    def _compare(self, bar_a: OHLCVBar, bar_b: OHLCVBar) -> list[Divergence]:
        """Compara dos barras y retorna las divergencias detectadas."""
        result = []

        price_diff = bar_b.close - bar_a.close
        delta_diff = bar_b.cumulative_delta - bar_a.cumulative_delta

        # Filtramos movimientos menores al umbral minimo.
        price_significant = abs(price_diff) >= self._min_price
        delta_significant = abs(delta_diff) >= self._min_delta

        # ── DIVERGENCIA REGULAR ───────────────────────────────────────────────
        # Precio y delta se mueven en direcciones opuestas.

        if price_significant and delta_significant:

            # Regular bajista: precio sube pero cum_delta baja.
            if price_diff > 0 and delta_diff < 0:
                result.append(Divergence(
                    type='regular',
                    direction='bearish',
                    bar_a=bar_a, bar_b=bar_b,
                    detail=(
                        f'Precio sube {price_diff:+.2f} pero cum_delta baja '
                        f'{delta_diff:+.0f} — debilitamiento alcista'
                    ),
                ))

            # Regular alcista: precio baja pero cum_delta sube.
            elif price_diff < 0 and delta_diff > 0:
                result.append(Divergence(
                    type='regular',
                    direction='bullish',
                    bar_a=bar_a, bar_b=bar_b,
                    detail=(
                        f'Precio baja {price_diff:+.2f} pero cum_delta sube '
                        f'{delta_diff:+.0f} — debilitamiento bajista'
                    ),
                ))

        # ── DIVERGENCIA OCULTA ────────────────────────────────────────────────
        # Delta avanza pero el precio no lo sigue (acumulacion/distribucion silenciosa).

        if delta_significant and not price_significant:

            # Oculta alcista: cum_delta sube pero precio no avanza.
            if delta_diff > 0:
                result.append(Divergence(
                    type='hidden',
                    direction='bullish',
                    bar_a=bar_a, bar_b=bar_b,
                    detail=(
                        f'Cum_delta sube {delta_diff:+.0f} pero precio '
                        f'sin cambio significativo ({price_diff:+.2f}) — '
                        f'acumulacion silenciosa'
                    ),
                ))

            # Oculta bajista: cum_delta baja pero precio no cae.
            elif delta_diff < 0:
                result.append(Divergence(
                    type='hidden',
                    direction='bearish',
                    bar_a=bar_a, bar_b=bar_b,
                    detail=(
                        f'Cum_delta baja {delta_diff:+.0f} pero precio '
                        f'sin cambio significativo ({price_diff:+.2f}) — '
                        f'distribucion silenciosa'
                    ),
                ))

        return result


class DivergenceRegistry:
    """
    Gestiona un DivergenceDetector por (symbol, timeframe).
    Punto de entrada para el TickRouter o cualquier consumidor que
    quiera divergencias de multiples simbolos y timeframes.
    """

    def __init__(
        self,
        window:         int   = 10,
        min_price_move: float = 0.0,
        min_delta_move: float = 0.0,
    ) -> None:
        self._window    = window
        self._min_price = min_price_move
        self._min_delta = min_delta_move
        self._detectors: dict[tuple[str, str], DivergenceDetector] = {}

    def update(self, bar: OHLCVBar) -> list[Divergence]:
        """
        Actualiza el detector del (symbol, timeframe) y retorna
        las divergencias detectadas en la ultima barra.
        """
        key = (bar.symbol, bar.timeframe)
        if key not in self._detectors:
            self._detectors[key] = DivergenceDetector(
                symbol=bar.symbol,
                timeframe=bar.timeframe,
                window=self._window,
                min_price_move=self._min_price,
                min_delta_move=self._min_delta,
            )
        detector = self._detectors[key]
        detector.update(bar)
        return detector.check_last_pair()

    def reset_session(self, symbol: str | None = None) -> None:
        """Resetea los detectores al inicio de cada sesion."""
        if symbol is None:
            for d in self._detectors.values():
                d.reset()
        else:
            for (sym, _), d in self._detectors.items():
                if sym == symbol:
                    d.reset()

    def get_detector(
        self, symbol: str, timeframe: str,
    ) -> DivergenceDetector | None:
        return self._detectors.get((symbol, timeframe))

