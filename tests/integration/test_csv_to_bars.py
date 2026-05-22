"""
Test de integracion: pipeline completo desde CSVReplaySource hasta barras OHLCVBar.
No usa mocks en el nucleo — ejercita el path real de produccion.
"""

from __future__ import annotations

import asyncio
from datetime import timezone
from pathlib import Path

import pytest

from src.contracts import OHLCVBar, FootprintBar, BookSnapshot
from src.core.bar_cache import BarCache
from src.core.bar_clock import BarClock
from src.core.tick_router import TickRouter
from src.sources.base import TickSourceConfig
from src.sources.csv_replay import CSVReplaySource

FIXTURE = Path('tests/fixtures/ticks_ggal_20240115.csv')

# ── Fixture de pytest: pipeline armado ───────────────────────────────────────

@pytest.fixture
def pipeline():
    """
    Construye y conecta todos los componentes del nucleo.
    Retorna un dict con los objetos principales y las listas de captura.
    """
    cache  = BarCache(max_bars=500)
    clock  = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=True)

    bars:       list[OHLCVBar]     = []
    footprints: list[FootprintBar] = []
    books:      list[BookSnapshot] = []

    router.on_bar(bars.append)
    router.on_footprint(footprints.append)
    router.on_book(books.append)

    router.subscribe_symbol('GGAL', ['1m', '5m'], tick_size=0.01)

    cfg    = TickSourceConfig(source_id='csv', symbols=['GGAL'])
    source = CSVReplaySource(cfg, path=FIXTURE, speed=0.0)
    source.on_tick(router.route)

    return {
        'router':     router,
        'cache':      cache,
        'source':     source,
        'bars':       bars,
        'footprints': footprints,
        'books':      books,
    }


# ── Tests del pipeline ────────────────────────────────────────────────────────

class TestPipelineCSVToBars:

    @pytest.mark.asyncio
    async def test_emite_barras_de_1m(self, pipeline):
        """El pipeline debe generar barras de 1m a partir del fixture."""
        await pipeline['source'].connect()
        # Disparamos heartbeats para cerrar la ultima barra activa.
        pipeline['router'].heartbeat_all(
            # Timestamp posterior a todos los ticks del fixture.
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )

        bars_1m = [b for b in pipeline['bars'] if b.timeframe == '1m']
        assert len(bars_1m) > 0

    @pytest.mark.asyncio
    async def test_emite_barras_de_5m(self, pipeline):
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        bars_5m = [b for b in pipeline['bars'] if b.timeframe == '5m']
        assert len(bars_5m) > 0

    @pytest.mark.asyncio
    async def test_timestamps_son_utc(self, pipeline):
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        for bar in pipeline['bars']:
            assert bar.timestamp.tzinfo == timezone.utc

    @pytest.mark.asyncio
    async def test_ohlcv_consistente(self, pipeline):
        """En cada barra: high >= open, close, low; low <= open, close, high."""
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        for bar in pipeline['bars']:
            if bar.is_gap:
                continue
            assert bar.high >= bar.open
            assert bar.high >= bar.close
            assert bar.high >= bar.low
            assert bar.low  <= bar.open
            assert bar.low  <= bar.close

    @pytest.mark.asyncio
    async def test_buy_mas_sell_igual_volume(self, pipeline):
        """buy_volume + sell_volume debe ser <= volume (pueden haber unknowns)."""
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        for bar in pipeline['bars']:
            if bar.is_gap:
                continue
            assert bar.buy_volume + bar.sell_volume <= bar.volume + 0.01  # float tolerance

    @pytest.mark.asyncio
    async def test_delta_consistente(self, pipeline):
        """delta == buy_volume - sell_volume."""
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        for bar in pipeline['bars']:
            expected_delta = round(bar.buy_volume - bar.sell_volume, 4)
            assert abs(bar.delta - expected_delta) < 0.01

    @pytest.mark.asyncio
    async def test_barras_de_gap_tienen_tick_count_cero(self, pipeline):
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        for bar in pipeline['bars']:
            if bar.is_gap:
                assert bar.tick_count == 0
                assert bar.volume     == 0.0

    @pytest.mark.asyncio
    async def test_cache_tiene_ultima_barra(self, pipeline):
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        latest = pipeline['cache'].latest('GGAL', '1m')
        assert latest is not None
        assert latest.symbol    == 'GGAL'
        assert latest.timeframe == '1m'

    @pytest.mark.asyncio
    async def test_footprints_emitidos(self, pipeline):
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        fps_1m = [f for f in pipeline['footprints'] if f.timeframe == '1m']
        assert len(fps_1m) > 0

    @pytest.mark.asyncio
    async def test_footprint_coincide_con_barra(self, pipeline):
        """Cada footprint debe tener un bar correspondiente con el mismo timestamp."""
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        bar_keys = {(b.symbol, b.timeframe, b.timestamp) for b in pipeline['bars']}
        for fp in pipeline['footprints']:
            assert (fp.symbol, fp.timeframe, fp.timestamp) in bar_keys

    @pytest.mark.asyncio
    async def test_books_emitidos_cuando_bid_ask_disponible(self, pipeline):
        """El fixture incluye bid/ask — debe haber snapshots del book."""
        await pipeline['source'].connect()
        assert len(pipeline['books']) > 0

    @pytest.mark.asyncio
    async def test_ticks_irregulares_no_afectan_barras(self, pipeline):
        """
        El fixture tiene ticks con precio=0 y size=0 al final.
        Estos deben ser descartados por el TickFilter y no aparecer en barras.
        """
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        for bar in pipeline['bars']:
            assert bar.open  > 0
            assert bar.close > 0
            assert bar.high  > 0
            assert bar.low   > 0

    @pytest.mark.asyncio
    async def test_barras_ordenadas_por_timestamp(self, pipeline):
        """Las barras de cada timeframe deben estar en orden cronologico."""
        await pipeline['source'].connect()
        pipeline['router'].heartbeat_all(
            __import__('datetime').datetime(2024, 1, 15, 14, 20, 0,
                                            tzinfo=timezone.utc)
        )
        for tf in ('1m', '5m'):
            bars_tf = [b for b in pipeline['bars'] if b.timeframe == tf]
            timestamps = [b.timestamp for b in bars_tf]
            assert timestamps == sorted(timestamps), f'Barras de {tf} no estan ordenadas'


