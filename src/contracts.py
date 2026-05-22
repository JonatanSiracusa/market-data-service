"""
Contrato publico del Market Data Service v1.
Todos los tipos de datos que fluyen por el sistema estan definidos aqui.
Los consumidores externos dependen de estos tipos y constantes.
No importar desde modulos internos — este modulo no tiene dependencias propias.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Literal

# ─── Constantes globales ────────────────────────────────────────────────────

MDS_CONTRACT_VERSION = '1'

# Segundos por timeframe. Usamos esta tabla para alinear periodos al epoch UTC.
TIMEFRAME_SECONDS: dict[str, int] = {
    '15s':  15,
    '30s':  30,
    '1m':   60,
    '3m':   180,
    '5m':   300,
    '10m':  600,
    '15m':  900,
    '30m':  1800,
    '1h':   3600,
    '2h':   7200,
    '3h':   10800,
    '4h':   14400,
    '1d':   86400,
}

SUPPORTED_TIMEFRAMES: list[str] = list(TIMEFRAME_SECONDS.keys())

# Condiciones que marcan un tick como irregular (no incluir en OHLCV).
# [VERIFICAR ETRADE-AR] Confirmar los codigos exactos con la fuente.
IRREGULAR_CONDITIONS: frozenset[str] = frozenset([
    'C', 'G', 'H', 'M', 'P', 'Q', 'T', 'U', 'Z',
])

# ─── Tipos literales ─────────────────────────────────────────────────────────

AggressorSide       = Literal['buy', 'sell', 'unknown']
AggressorConfidence = Literal['quote', 'tick', 'unknown']

# ─── Tipos de entrada ────────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class EnrichedTick:
    """
    Tick normalizado y enriquecido. Representacion interna unica del MDS.
    Todas las fuentes producen EnrichedTick. Todos los componentes del nucleo
    trabajan con este tipo — nunca con datos crudos de la fuente.

    Campos requeridos: symbol, price, size, timestamp, source.
    El resto tiene defaults para permitir construccion incremental en tests.
    """

    symbol:    str
    price:     float
    size:      float        # volumen nominal (ej: monto nominal en acciones ARG)
    timestamp: datetime     # UTC, siempre

    source: str             # 'etrade_ar' | 'yfinance' | 'csv'

    # Asignado por AggressorClassifier (Lee-Ready).
    aggressor_side:       AggressorSide       = 'unknown'
    aggressor_confidence: AggressorConfidence = 'unknown'

    # Snapshot del bid/ask en el momento del tick.
    # None si la fuente no lo provee.
    bid_price: float | None = None
    bid_size:  float | None = None
    ask_price: float | None = None
    ask_size:  float | None = None

    # Condiciones del tick segun el exchange.
    # [VERIFICAR ETRADE-AR] formato exacto de los codigos.
    conditions: tuple[str, ...] = dataclasses.field(default_factory=tuple)
    irregular:  bool = False

# ─── Tipos de salida — barras ────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class OHLCVBar:
    """
    Barra OHLCV cerrada con order flow nivel A y C incluidos.
    Producida por BarBuilder al cierre de cada periodo.
    timestamp marca el CIERRE del periodo (no el inicio).
    """

    symbol:    str
    timeframe: str
    timestamp: datetime     # UTC

    open:   float
    high:   float
    low:    float
    close:  float
    volume: float           # volumen nominal total del periodo

    # Order flow — nivel A
    buy_volume:  float      # volumen nominal de ticks clasificados como buy
    sell_volume: float      # volumen nominal de ticks clasificados como sell

    # Order flow — nivel C
    delta:            float     # buy_volume - sell_volume de esta barra
    cumulative_delta: float     # delta acumulado desde el inicio de la sesion
    delta_high:       float     # delta running maximo intra-barra
    delta_low:        float     # delta running minimo intra-barra

    tick_count: int
    is_gap:     bool            # True si la barra se genero sin ticks (relleno)
    source:     str             # fuente primaria de los ticks de la barra

    # ── Propiedades derivadas ─────────────────────────────────────────────────

    @property
    def price_move(self) -> float:
        """Movimiento neto del precio en la barra (close - open)."""
        return self.close - self.open

    @property
    def price_range(self) -> float:
        """Rango total de la barra (high - low)."""
        return self.high - self.low

    @property
    def delta_efficiency(self) -> float | None:
        """
        Delta normalizado por volumen: delta / volume.
        Rango: -1.0 a +1.0.
        +1.0 = todo el volumen fue buy aggressor.
        -1.0 = todo el volumen fue sell aggressor.
        Cercano a 0 = barra muy contestada (absorcion).
        None si volume == 0.
        """
        if self.volume == 0:
            return None
        return round(self.delta / self.volume, 4)

    @property
    def effort_vs_result(self) -> float | None:
        """
        Esfuerzo (delta) relativo al resultado (movimiento de precio).
        Mide cuanto delta se "consumio" por peso de movimiento de precio.

        Valor alto: mucho delta para poco movimiento → absorcion.
        Valor bajo: poco delta para mucho movimiento → movimiento "facil".
        None si price_move == 0 (barra doji).

        Ejemplo:
            delta=+500.000, close-open=+5.00 → effort_vs_result=100.000
            Interpretar: se necesitaron 100k nominales por cada peso de movimiento.
        """
        move = abs(self.price_move)
        if move == 0:
            return None
        return round(abs(self.delta) / move, 2)

    @property
    def delta_vs_price_direction(self) -> str:
        """
        Relacion entre la direccion del delta y la del precio.
        'aligned'    — delta y precio en la misma direccion (confirmacion).
        'divergent'  — delta y precio en direccion opuesta (divergencia).
        'neutral'    — alguno de los dos es cero (sin señal clara).
        """
        if self.delta == 0 or self.price_move == 0:
            return 'neutral'
        if (self.delta > 0) == (self.price_move > 0):
            return 'aligned'
        return 'divergent'

    def to_ws_message(self) -> dict:
        """Serializa la barra al envelope de WebSocket."""
        return {
            'v':                MDS_CONTRACT_VERSION,
            'type':             'bar',
            'symbol':           self.symbol,
            'tf':               self.timeframe,
            'ts':               self.timestamp.isoformat(),
            'src':              self.source,
            'open':             self.open,
            'high':             self.high,
            'low':              self.low,
            'close':            self.close,
            'volume':           self.volume,
            'buy_volume':       self.buy_volume,
            'sell_volume':      self.sell_volume,
            'delta':            self.delta,
            'cumulative_delta': self.cumulative_delta,
            'delta_high':       self.delta_high,
            'delta_low':        self.delta_low,
            'tick_count':       self.tick_count,
            'is_gap':           self.is_gap,
            # Incluido para compatibilidad con consumidores legacy
            'frequency':        self.timeframe,
        }


# ─── Tipos de salida — footprint ─────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class FootprintLevel:
    """Volumen comprador y vendedor en un unico nivel de precio."""

    price:       float
    buy_volume:  float
    sell_volume: float

    @property
    def delta(self) -> float:
        return self.buy_volume - self.sell_volume

    @property
    def total_volume(self) -> float:
        return self.buy_volume + self.sell_volume

    @property
    def buy_sell_ratio(self) -> float | None:
        """Ratio buy/sell. None si sell_volume == 0."""
        if self.sell_volume == 0:
            return None
        return self.buy_volume / self.sell_volume

    @property
    def sell_buy_ratio(self) -> float | None:
        """Ratio sell/buy. None si buy_volume == 0."""
        if self.buy_volume == 0:
            return None
        return self.sell_volume / self.buy_volume

    def to_dict(self) -> dict:
        return {
            'price':    self.price,
            'buy_vol':  self.buy_volume,
            'sell_vol': self.sell_volume,
            'delta':    self.delta,
        }


@dataclasses.dataclass(frozen=True)
class FootprintBar:
    """
    Footprint completo de una barra: volumen por nivel de precio.
    Emitida junto con OHLCVBar al cierre del periodo.
    Los niveles estan ordenados por precio ascendente.
    """

    symbol:    str
    timeframe: str
    timestamp: datetime     # UTC, mismo timestamp que la OHLCVBar correspondiente
    tick_size: float        # granularidad de los niveles de precio

    levels: tuple[FootprintLevel, ...]

    imbalance_threshold: float = 3.0

    # ── Propiedades derivadas ─────────────────────────────────────────────────

    @property
    def delta_pos(self) -> float:
        """
        Suma de todos los deltas positivos por nivel.
        Mide la iniciativa compradora distribuida en el rango de la barra.
        Distinto a bar.delta: dos barras con igual delta total pueden tener
        muy distinto delta_pos (asimetria interna).
        """
        return sum(lvl.delta for lvl in self.levels if lvl.delta > 0)

    @property
    def delta_neg(self) -> float:
        """
        Suma de todos los deltas negativos por nivel.
        Retorna un valor negativo o cero.
        """
        return sum(lvl.delta for lvl in self.levels if lvl.delta < 0)

    @property
    def bar_poc(self) -> FootprintLevel | None:
        """
        Nivel con mayor volumen total dentro de esta barra especifica.
        Distinto al POC de sesion del Volume Profile.
        Indica en que precio se hizo el mayor acuerdo de esta barra.
        """
        if not self.levels:
            return None
        return max(self.levels, key=lambda l: l.total_volume)

    @property
    def total_volume(self) -> float:
        """Volumen total de la barra (suma de todos los niveles)."""
        return sum(lvl.total_volume for lvl in self.levels)

    # ── Metodos de analisis ───────────────────────────────────────────────────

    def imbalanced_levels(self) -> list[dict]:
        """Retorna los niveles donde el ratio buy/sell o sell/buy supera el umbral."""
        result = []
        for lvl in self.levels:
            buy_ratio = lvl.buy_sell_ratio
            if buy_ratio is not None and buy_ratio >= self.imbalance_threshold:
                result.append({'price': lvl.price, 'ratio': round(buy_ratio, 2), 'side': 'buy'})
                continue
            sell_ratio = lvl.sell_buy_ratio
            if sell_ratio is not None and sell_ratio >= self.imbalance_threshold:
                result.append({'price': lvl.price, 'ratio': round(sell_ratio, 2), 'side': 'sell'})
        return result

    def stacked_imbalances(self, min_stack: int = 3) -> list[dict]:
        """
        Detecta grupos de N o mas niveles consecutivos con imbalance
        en la misma direccion.

        Un stacked imbalance es una zona de rechazo o acumulacion fuerte:
        varios niveles seguidos dominados por el mismo lado sin interrupcion.

        Retorna lista de: {price_from, price_to, side, count, levels}
        """
        if len(self.levels) < min_stack:
            return []

        imbalanced = self.imbalanced_levels()
        if not imbalanced:
            return []

        # Indexamos por precio para lookup rapido.
        imb_by_price = {d['price']: d['side'] for d in imbalanced}

        result  = []
        i       = 0
        prices  = [lvl.price for lvl in self.levels]   # ordenados asc

        while i < len(prices):
            price = prices[i]
            if price not in imb_by_price:
                i += 1
                continue

            side  = imb_by_price[price]
            stack = [price]
            j     = i + 1

            # Buscamos consecutivos del mismo lado.
            while j < len(prices):
                next_price = prices[j]
                if imb_by_price.get(next_price) == side:
                    stack.append(next_price)
                    j += 1
                else:
                    break

            if len(stack) >= min_stack:
                result.append({
                    'price_from': stack[0],
                    'price_to':   stack[-1],
                    'side':       side,
                    'count':      len(stack),
                    'prices':     stack,
                })
            i = j if j > i + 1 else i + 1

        return result

    def absorption_levels(
        self,
        min_volume_pct: float = 0.15,
        max_delta_pct:  float = 0.10,
    ) -> list[dict]:
        """
        Detecta niveles con alto volumen pero delta bajo — absorcion.

        Un nivel de absorcion indica que un participante grande esta del
        otro lado absorbiendo toda la actividad. Si hay absorcion compradora
        (mucho sell aggressor pero el precio no baja), hay un comprador grande
        sosteniendo ese nivel. Y viceversa.

        min_volume_pct: el nivel debe tener al menos este % del volumen total.
        max_delta_pct:  el |delta / total_volume| del nivel debe ser <= este %.

        Retorna lista de: {price, total_volume, delta, delta_pct, absorbed_side}
        """
        if not self.levels:
            return []

        total = self.total_volume
        if total == 0:
            return []

        result = []
        for lvl in self.levels:
            if lvl.total_volume < total * min_volume_pct:
                continue
            if lvl.total_volume == 0:
                continue

            delta_pct = abs(lvl.delta) / lvl.total_volume
            if delta_pct > max_delta_pct:
                continue

            # El lado "absorbente" es el que tiene MENOS volumen pero sostiene el precio.
            # Si sell > buy: hay mas vendedores pero el precio no cae.
            # El comprador (buy, menor volumen) esta absorbiendo al vendedor.
            absorbing_side = 'buy' if lvl.sell_volume > lvl.buy_volume else 'sell'

            result.append({
                'price':          lvl.price,
                'total_volume':   lvl.total_volume,
                'buy_volume':     lvl.buy_volume,
                'sell_volume':    lvl.sell_volume,
                'delta':          lvl.delta,
                'delta_pct':      round(delta_pct * 100, 2),
                'absorbing_side': absorbing_side,   # quien absorbe (el mas fuerte)
            })

        return result

    def unfinished_auction(self, min_delta_ratio: float = 0.20) -> dict | None:
        """
        Detecta si la barra cierra con una subasta incompleta en el extremo.

        Una subasta incompleta ocurre cuando la barra cierra en el high o el low
        sin haber "completado" el movimiento — el nivel extremo no muestra
        rechazo suficiente del otro lado. El mercado probablemente volvera
        a ese precio en la proxima sesion.

        Condicion:
          - La barra cierra en el nivel mas alto (close == max_price):
            si el nivel alto no tiene sell_volume significativo → subasta alcista incompleta
          - La barra cierra en el nivel mas bajo (close == min_price):
            si el nivel bajo no tiene buy_volume significativo → subasta bajista incompleta

        min_delta_ratio: el ratio |delta / total_volume| del nivel extremo
                         debe ser >= este valor para considerarse "incompleto".
                         Un valor bajo indica poca oposicion → incompleta.

        Retorna dict con 'direction' y 'extreme_price', o None si no aplica.
        """
        if len(self.levels) < 2:
            return None

        sorted_levels = sorted(self.levels, key=lambda l: l.price)
        low_lvl  = sorted_levels[0]
        high_lvl = sorted_levels[-1]

        # Subasta alcista incompleta: nivel alto con poco sell aggressor.
        if high_lvl.total_volume > 0:
            sell_ratio = high_lvl.sell_volume / high_lvl.total_volume
            if sell_ratio < min_delta_ratio:
                return {
                    'direction':     'up',
                    'extreme_price': high_lvl.price,
                    'sell_ratio':    round(sell_ratio, 3),
                    'detail':        'Poca oposicion vendedora en el maximo — mercado puede volver',
                }

        # Subasta bajista incompleta: nivel bajo con poco buy aggressor.
        if low_lvl.total_volume > 0:
            buy_ratio = low_lvl.buy_volume / low_lvl.total_volume
            if buy_ratio < min_delta_ratio:
                return {
                    'direction':     'down',
                    'extreme_price': low_lvl.price,
                    'buy_ratio':     round(buy_ratio, 3),
                    'detail':        'Poca oposicion compradora en el minimo — mercado puede volver',
                }

        return None

    def to_ws_message(self) -> dict:
        imb  = self.imbalanced_levels()
        stk  = self.stacked_imbalances()
        abs_ = self.absorption_levels()
        ua   = self.unfinished_auction()
        poc  = self.bar_poc

        return {
            'v':         MDS_CONTRACT_VERSION,
            'type':      'footprint',
            'symbol':    self.symbol,
            'tf':        self.timeframe,
            'ts':        self.timestamp.isoformat(),
            'tick_size': self.tick_size,
            'levels':    [lvl.to_dict() for lvl in self.levels],
            # Metricas de la barra
            'delta_pos':          self.delta_pos,
            'delta_neg':          self.delta_neg,
            'bar_poc':            poc.price if poc else None,
            # Analisis
            'imbalanced_levels':  imb,
            'stacked_imbalances': stk,
            'absorption_levels':  abs_,
            'unfinished_auction': ua,
        }


# ─── Tipos de salida — order book ────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class BookLevel:
    """Un nivel del order book L2."""
    price: float
    size:  float

    def to_dict(self) -> dict:
        return {'price': self.price, 'size': self.size}


@dataclasses.dataclass(frozen=True)
class BookSnapshot:
    """
    Snapshot del order book L2 con hasta 5 niveles bid y 5 niveles ask.
    Emitido por BookManager cuando el book cambia.
    [VERIFICAR ETRADE-AR] confirmar cantidad maxima de niveles disponibles.
    """

    symbol:    str
    timestamp: datetime     # UTC

    bids: tuple[BookLevel, ...]  # precio descendente (mejor bid primero)
    asks: tuple[BookLevel, ...]  # precio ascendente (mejor ask primero)

    @property
    def best_bid(self) -> BookLevel | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> BookLevel | None:
        return self.asks[0] if self.asks else None

    @property
    def spread(self) -> float | None:
        if self.bids and self.asks:
            return round(self.asks[0].price - self.bids[0].price, 4)
        return None

    @property
    def mid_price(self) -> float | None:
        if self.bids and self.asks:
            return (self.bids[0].price + self.asks[0].price) / 2
        return None

    @property
    def bid_depth(self) -> float:
        return sum(lvl.size for lvl in self.bids)

    @property
    def ask_depth(self) -> float:
        return sum(lvl.size for lvl in self.asks)

    def to_ws_message(self) -> dict:
        return {
            'v':         MDS_CONTRACT_VERSION,
            'type':      'book',
            'symbol':    self.symbol,
            'ts':        self.timestamp.isoformat(),
            'bids':      [lvl.to_dict() for lvl in self.bids],
            'asks':      [lvl.to_dict() for lvl in self.asks],
            'spread':    self.spread,
            'mid':       self.mid_price,
            'bid_depth': self.bid_depth,
            'ask_depth': self.ask_depth,
        }

