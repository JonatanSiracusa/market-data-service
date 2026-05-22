"""
Tests de las nuevas funcionalidades de FootprintBar y DivergenceDetector.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.contracts import FootprintBar, FootprintLevel, OHLCVBar
from src.core.divergence_detector import DivergenceDetector, DivergenceRegistry


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ts(minute: int = 1) -> datetime:
    return datetime(2024, 1, 15, 14, minute, 0, tzinfo=timezone.utc)


def _make_fp(
    levels: list[tuple[float, float, float]],
    imbalance_threshold: float = 3.0,
) -> FootprintBar:
    """levels = [(price, buy_vol, sell_vol), ...]"""
    return FootprintBar(
        symbol='GGAL', timeframe='5m',
        timestamp=_ts(),
        tick_size=0.01,
        imbalance_threshold=imbalance_threshold,
        levels=tuple(
            FootprintLevel(price=p, buy_volume=b, sell_volume=s)
            for p, b, s in levels
        ),
    )


def _make_bar(
    close:            float,
    open_:            float = None,
    high:             float = None,
    low:              float = None,
    delta:            float = 0.0,
    cumulative_delta: float = 0.0,
    minute:           int   = 1,
    is_gap:           bool  = False,
) -> OHLCVBar:
    c = close
    o = open_ if open_ is not None else c
    h = high  if high  is not None else c
    l = low   if low   is not None else c
    return OHLCVBar(
        symbol='GGAL', timeframe='5m',
        timestamp=_ts(minute),
        open=o, high=h, low=l, close=c,
        volume=abs(delta) * 2 if delta != 0 else 100_000,
        buy_volume=max(delta, 0),
        sell_volume=max(-delta, 0),
        delta=delta,
        cumulative_delta=cumulative_delta,
        delta_high=delta, delta_low=0.0,
        tick_count=10, is_gap=is_gap, source='test',
    )


# ── Tests FootprintBar: delta_pos / delta_neg ─────────────────────────────────

class TestDeltaPosNeg:

    def test_delta_pos_solo_positivos(self):
        fp = _make_fp([
            (285.50, 200_000, 50_000),    # delta = +150k
            (285.60, 100_000, 30_000),    # delta = +70k
            (285.40, 20_000,  80_000),    # delta = -60k
        ])
        assert fp.delta_pos == 220_000   # 150k + 70k

    def test_delta_neg_solo_negativos(self):
        fp = _make_fp([
            (285.50, 200_000, 50_000),    # delta = +150k
            (285.40, 20_000,  80_000),    # delta = -60k
            (285.30, 10_000, 100_000),    # delta = -90k
        ])
        assert fp.delta_neg == -150_000  # -60k + -90k

    def test_delta_pos_cero_cuando_todos_negativos(self):
        fp = _make_fp([(285.40, 0, 100_000)])
        assert fp.delta_pos == 0.0

    def test_delta_neg_cero_cuando_todos_positivos(self):
        fp = _make_fp([(285.50, 100_000, 0)])
        assert fp.delta_neg == 0.0

    def test_delta_pos_mas_delta_neg_igual_a_delta_total(self):
        fp = _make_fp([
            (285.50, 200_000, 50_000),
            (285.40, 20_000,  80_000),
            (285.60, 100_000, 30_000),
        ])
        total_delta = sum(lvl.delta for lvl in fp.levels)
        assert abs((fp.delta_pos + fp.delta_neg) - total_delta) < 0.01


# ── Tests FootprintBar: bar_poc ───────────────────────────────────────────────

class TestBarPoc:

    def test_poc_es_nivel_con_mayor_volumen(self):
        fp = _make_fp([
            (285.40, 10_000,  10_000),   # vol = 20k
            (285.50, 200_000, 50_000),   # vol = 250k ← mayor
            (285.60, 80_000,  30_000),   # vol = 110k
        ])
        assert fp.bar_poc.price == 285.50

    def test_poc_none_cuando_sin_niveles(self):
        fp = FootprintBar(
            symbol='GGAL', timeframe='5m',
            timestamp=_ts(), tick_size=0.01, levels=(),
        )
        assert fp.bar_poc is None

    def test_poc_incluye_buy_y_sell(self):
        fp = _make_fp([
            (285.50, 10_000, 190_000),   # vol = 200k (mucho sell)
            (285.60, 90_000,  90_000),   # vol = 180k
        ])
        assert fp.bar_poc.price == 285.50


# ── Tests FootprintBar: stacked_imbalances ────────────────────────────────────

class TestStackedImbalances:

    def test_detecta_stack_comprador(self):
        # 3 niveles consecutivos con ratio buy/sell >= 3
        fp = _make_fp([
            (285.50, 300_000, 50_000),   # ratio 6:1 buy
            (285.60, 400_000, 80_000),   # ratio 5:1 buy
            (285.70, 250_000, 60_000),   # ratio ~4:1 buy
            (285.80, 100_000, 90_000),   # balanceado
        ])
        stacks = fp.stacked_imbalances(min_stack=3)
        assert len(stacks) == 1
        assert stacks[0]['side']  == 'buy'
        assert stacks[0]['count'] == 3

    def test_detecta_stack_vendedor(self):
        fp = _make_fp([
            (285.40, 20_000, 300_000),
            (285.50, 30_000, 200_000),
            (285.60, 15_000, 250_000),
        ])
        stacks = fp.stacked_imbalances(min_stack=3)
        assert len(stacks) == 1
        assert stacks[0]['side'] == 'sell'

    def test_no_detecta_si_no_hay_suficientes(self):
        fp = _make_fp([
            (285.50, 300_000, 50_000),   # buy
            (285.60, 100_000, 90_000),   # balanceado — rompe la racha
            (285.70, 250_000, 60_000),   # buy
        ])
        stacks = fp.stacked_imbalances(min_stack=3)
        assert stacks == []

    def test_min_stack_configurable(self):
        fp = _make_fp([
            (285.50, 300_000, 50_000),
            (285.60, 400_000, 80_000),
        ])
        assert fp.stacked_imbalances(min_stack=2) != []
        assert fp.stacked_imbalances(min_stack=3) == []

    def test_rango_de_precios_correcto(self):
        fp = _make_fp([
            (285.50, 300_000, 50_000),
            (285.60, 400_000, 80_000),
            (285.70, 250_000, 60_000),
        ])
        stack = fp.stacked_imbalances(min_stack=3)[0]
        assert stack['price_from'] == 285.50
        assert stack['price_to']   == 285.70


# ── Tests FootprintBar: absorption_levels ─────────────────────────────────────

class TestAbsorptionLevels:

    def test_detecta_absorcion(self):
        fp = _make_fp([
            (285.50, 490_000, 510_000),  # vol alto, delta ~0 → absorcion
            (285.60, 10_000,  20_000),   # vol bajo → no llega al umbral
        ])
        abs_lvls = fp.absorption_levels(min_volume_pct=0.40, max_delta_pct=0.05)
        assert len(abs_lvls) == 1
        assert abs_lvls[0]['price'] == 285.50

    def test_nivel_bajo_volumen_no_es_absorcion(self):
        fp = _make_fp([
            (285.50, 100_000, 800_000),  # vol = 900k
            (285.60, 5_000,   4_000),    # vol = 9k → muy bajo
        ])
        abs_lvls = fp.absorption_levels(min_volume_pct=0.15)
        # 285.60 tiene 1% del volumen total — no llega al umbral
        assert all(a['price'] != 285.60 for a in abs_lvls)

    def test_absorbed_side_correcto(self):
        fp = _make_fp([
            (285.50, 200_000, 210_000),  # sell > buy → el comprador absorbe
        ])
        abs_lvls = fp.absorption_levels(min_volume_pct=0.50, max_delta_pct=0.05)
        if abs_lvls:
            # sell_volume > buy_volume: hay mas vendedores pero el precio no cae.
            # El comprador esta absorbiendo → absorbing_side = 'buy'
            assert abs_lvls[0]['absorbing_side'] == 'buy'

    def test_sin_niveles_retorna_vacio(self):
        fp = FootprintBar(
            symbol='GGAL', timeframe='5m',
            timestamp=_ts(), tick_size=0.01, levels=(),
        )
        assert fp.absorption_levels() == []


# ── Tests FootprintBar: unfinished_auction ────────────────────────────────────

class TestUnfinishedAuction:

    def test_detecta_subasta_alcista_incompleta(self):
        # Nivel alto con poca oposicion vendedora
        fp = _make_fp([
            (285.50, 200_000, 150_000),  # nivel bajo — balanceado
            (285.80, 300_000,  10_000),  # nivel alto — poca venta → incompleta
        ])
        ua = fp.unfinished_auction(min_delta_ratio=0.15)
        assert ua is not None
        assert ua['direction']     == 'up'
        assert ua['extreme_price'] == 285.80

    def test_detecta_subasta_bajista_incompleta(self):
        # Nivel bajo con poca oposicion compradora
        fp = _make_fp([
            (285.20, 5_000,  300_000),   # nivel bajo — poca compra → incompleta
            (285.50, 150_000, 200_000),  # nivel alto
        ])
        ua = fp.unfinished_auction(min_delta_ratio=0.15)
        assert ua is not None
        assert ua['direction']     == 'down'
        assert ua['extreme_price'] == 285.20

    def test_sin_subasta_incompleta_cuando_hay_oposicion(self):
        fp = _make_fp([
            (285.20, 200_000, 300_000),  # nivel bajo — hay buy (66%)
            (285.80, 300_000, 200_000),  # nivel alto — hay sell (40%)
        ])
        ua = fp.unfinished_auction(min_delta_ratio=0.15)
        assert ua is None

    def test_sin_niveles_retorna_none(self):
        fp = FootprintBar(
            symbol='GGAL', timeframe='5m',
            timestamp=_ts(), tick_size=0.01, levels=(),
        )
        assert fp.unfinished_auction() is None

    def test_un_solo_nivel_retorna_none(self):
        fp = _make_fp([(285.50, 100_000, 50_000)])
        assert fp.unfinished_auction() is None


# ── Tests OHLCVBar: nuevas propiedades ────────────────────────────────────────

class TestOHLCVBarProperties:

    def test_delta_efficiency_normalizado(self):
        bar = _make_bar(close=286.0, delta=500_000)
        bar2 = OHLCVBar(
            symbol='GGAL', timeframe='5m', timestamp=_ts(),
            open=285.0, high=286.0, low=285.0, close=286.0,
            volume=1_000_000, buy_volume=750_000, sell_volume=250_000,
            delta=500_000, cumulative_delta=500_000,
            delta_high=500_000, delta_low=0.0,
            tick_count=10, is_gap=False, source='test',
        )
        eff = bar2.delta_efficiency
        assert eff is not None
        assert abs(eff - 0.5) < 0.001   # 500k / 1000k = 0.5

    def test_delta_efficiency_none_cuando_volume_cero(self):
        bar = OHLCVBar(
            symbol='GGAL', timeframe='5m', timestamp=_ts(),
            open=285.0, high=285.0, low=285.0, close=285.0,
            volume=0, buy_volume=0, sell_volume=0,
            delta=0, cumulative_delta=0,
            delta_high=0, delta_low=0,
            tick_count=0, is_gap=True, source='test',
        )
        assert bar.delta_efficiency is None

    def test_effort_vs_result(self):
        bar = OHLCVBar(
            symbol='GGAL', timeframe='5m', timestamp=_ts(),
            open=285.0, high=287.0, low=285.0, close=287.0,
            volume=1_000_000, buy_volume=600_000, sell_volume=400_000,
            delta=200_000, cumulative_delta=200_000,
            delta_high=200_000, delta_low=0,
            tick_count=10, is_gap=False, source='test',
        )
        evr = bar.effort_vs_result
        assert evr is not None
        # delta=200k, price_move=2 → 100k por peso
        assert abs(evr - 100_000.0) < 1

    def test_effort_vs_result_none_cuando_doji(self):
        bar = _make_bar(close=285.0, open_=285.0, delta=100_000)
        assert bar.effort_vs_result is None

    def test_delta_vs_price_aligned(self):
        bar = OHLCVBar(
            symbol='GGAL', timeframe='5m', timestamp=_ts(),
            open=285.0, high=286.0, low=285.0, close=286.0,
            volume=500_000, buy_volume=300_000, sell_volume=200_000,
            delta=100_000, cumulative_delta=100_000,
            delta_high=100_000, delta_low=0,
            tick_count=5, is_gap=False, source='test',
        )
        assert bar.delta_vs_price_direction == 'aligned'

    def test_delta_vs_price_divergent(self):
        bar = OHLCVBar(
            symbol='GGAL', timeframe='5m', timestamp=_ts(),
            open=285.0, high=286.0, low=285.0, close=286.0,
            volume=500_000, buy_volume=200_000, sell_volume=300_000,
            delta=-100_000, cumulative_delta=-100_000,
            delta_high=0, delta_low=-100_000,
            tick_count=5, is_gap=False, source='test',
        )
        assert bar.delta_vs_price_direction == 'divergent'

    def test_price_range(self):
        bar = OHLCVBar(
            symbol='GGAL', timeframe='5m', timestamp=_ts(),
            open=285.0, high=287.0, low=284.0, close=286.0,
            volume=100_000, buy_volume=60_000, sell_volume=40_000,
            delta=20_000, cumulative_delta=20_000,
            delta_high=20_000, delta_low=0,
            tick_count=5, is_gap=False, source='test',
        )
        assert bar.price_range == pytest.approx(3.0)
        assert bar.price_move  == pytest.approx(1.0)


# ── Tests DivergenceDetector ──────────────────────────────────────────────────

class TestDivergenceDetector:

    def test_sin_barras_no_detecta(self):
        det = DivergenceDetector('GGAL', '5m')
        assert det.check() == []

    def test_una_barra_no_detecta(self):
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=285.0, cumulative_delta=100_000))
        assert det.check() == []

    def test_divergencia_regular_bajista(self):
        """Precio sube, cum_delta baja → debilitamiento alcista."""
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=285.0, cumulative_delta= 200_000, minute=1))
        det.update(_make_bar(close=286.0, cumulative_delta= 100_000, minute=2))
        divs = det.check_last_pair()
        assert len(divs) == 1
        assert divs[0].type      == 'regular'
        assert divs[0].direction == 'bearish'

    def test_divergencia_regular_alcista(self):
        """Precio baja, cum_delta sube → debilitamiento bajista."""
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=286.0, cumulative_delta=100_000, minute=1))
        det.update(_make_bar(close=285.0, cumulative_delta=200_000, minute=2))
        divs = det.check_last_pair()
        assert len(divs) == 1
        assert divs[0].type      == 'regular'
        assert divs[0].direction == 'bullish'

    def test_divergencia_oculta_alcista(self):
        """Cum_delta sube, precio sin cambio → acumulacion silenciosa."""
        det = DivergenceDetector('GGAL', '5m', min_price_move=1.0)
        det.update(_make_bar(close=285.0, cumulative_delta=100_000, minute=1))
        det.update(_make_bar(close=285.2, cumulative_delta=300_000, minute=2))
        divs = det.check_last_pair()
        assert any(d.type == 'hidden' and d.direction == 'bullish' for d in divs)

    def test_divergencia_oculta_bajista(self):
        """Cum_delta baja, precio sin cambio → distribucion silenciosa."""
        det = DivergenceDetector('GGAL', '5m', min_price_move=1.0)
        det.update(_make_bar(close=285.0, cumulative_delta= 200_000, minute=1))
        det.update(_make_bar(close=285.2, cumulative_delta=-100_000, minute=2))
        divs = det.check_last_pair()
        assert any(d.type == 'hidden' and d.direction == 'bearish' for d in divs)

    def test_sin_divergencia_cuando_alineados(self):
        """Precio sube y cum_delta sube → confirmacion, sin divergencia."""
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=285.0, cumulative_delta=100_000, minute=1))
        det.update(_make_bar(close=286.0, cumulative_delta=200_000, minute=2))
        divs = det.check_last_pair()
        regular = [d for d in divs if d.type == 'regular']
        assert regular == []

    def test_gaps_se_ignoran(self):
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=285.0, cumulative_delta=100_000, minute=1))
        det.update(_make_bar(close=286.0, cumulative_delta=50_000,  minute=2, is_gap=True))
        # La barra de gap no se agrego
        assert det.bar_count == 1

    def test_ventana_deslizante(self):
        det = DivergenceDetector('GGAL', '5m', window=3)
        for i in range(5):
            det.update(_make_bar(close=285.0 + i, cumulative_delta=float(i * 1000), minute=i+1))
        # La ventana solo mantiene las ultimas 3 barras
        assert det.bar_count == 3

    def test_reset(self):
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=285.0, cumulative_delta=100_000))
        det.reset()
        assert det.bar_count == 0

    def test_to_dict(self):
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=285.0, cumulative_delta=200_000, minute=1))
        det.update(_make_bar(close=286.0, cumulative_delta=100_000, minute=2))
        divs = det.check_last_pair()
        assert len(divs) == 1
        d = divs[0].to_dict()
        assert 'type'        in d
        assert 'direction'   in d
        assert 'timestamp'   in d
        assert 'cum_delta_a' in d
        assert 'cum_delta_b' in d
        assert 'detail'      in d

    def test_str_representation(self):
        det = DivergenceDetector('GGAL', '5m')
        det.update(_make_bar(close=285.0, cumulative_delta=200_000, minute=1))
        det.update(_make_bar(close=286.0, cumulative_delta=100_000, minute=2))
        divs = det.check_last_pair()
        s = str(divs[0])
        assert 'REGULAR' in s
        assert 'BEARISH'  in s
        assert 'GGAL'     in s


# ── Tests DivergenceRegistry ──────────────────────────────────────────────────

class TestDivergenceRegistry:

    def test_crea_detector_por_clave(self):
        reg = DivergenceRegistry()
        reg.update(_make_bar(close=285.0, cumulative_delta=100_000, minute=1))
        bar = OHLCVBar(
            symbol='YPFD', timeframe='5m', timestamp=_ts(2),
            open=9000.0, high=9000.0, low=9000.0, close=9000.0,
            volume=100_000, buy_volume=60_000, sell_volume=40_000,
            delta=20_000, cumulative_delta=20_000,
            delta_high=20_000, delta_low=0,
            tick_count=5, is_gap=False, source='test',
        )
        reg.update(bar)
        assert reg.get_detector('GGAL', '5m') is not None
        assert reg.get_detector('YPFD', '5m') is not None

    def test_reset_session_por_simbolo(self):
        reg = DivergenceRegistry()
        reg.update(_make_bar(close=285.0, cumulative_delta=100_000, minute=1))
        reg.reset_session('GGAL')
        assert reg.get_detector('GGAL', '5m').bar_count == 0

    def test_update_retorna_divergencias(self):
        reg = DivergenceRegistry()
        reg.update(_make_bar(close=285.0, cumulative_delta=200_000, minute=1))
        divs = reg.update(_make_bar(close=286.0, cumulative_delta=100_000, minute=2))
        assert len(divs) == 1
        assert divs[0].type == 'regular'


