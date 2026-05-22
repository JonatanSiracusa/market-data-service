"""
Test de integracion round-trip de persistencia.

Flujo completo:
    1. Pipeline procesa ticks desde CSVReplaySource (fixture)
    2. TickWriter persiste los ticks en CSV bajo tmp_path
    3. BarWriter persiste las barras resultantes
    4. CSVReplaySource lee los ticks persistidos
    5. Verificamos que lo que se lee es igual a lo que se escribio

Esto garantiza que el ciclo escritura → lectura es consistente
y que los ticks persistidos pueden ser usados para backtesting.
"""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timezone, date
from pathlib import Path

import pytest

from src.contracts import EnrichedTick, OHLCVBar
from src.core.bar_cache  import BarCache
from src.core.bar_clock  import BarClock
from src.core.tick_router import TickRouter
from src.persistence.file_manager import FileManager
from src.persistence.tick_writer  import TickWriterManager
from src.persistence.bar_writer   import BarWriterManager
from src.sources.base       import TickSourceConfig
from src.sources.csv_replay import CSVReplaySource

FIXTURE = Path('tests/fixtures/ticks_ggal_20240115.csv')

# Fecha de los ticks del fixture.
FIXTURE_DATE = date(2024, 1, 15)


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _run_pipeline(
    tick_writer_mgr: TickWriterManager | None = None,
    bar_writer_mgr:  BarWriterManager  | None = None,
) -> tuple[list[EnrichedTick], list[OHLCVBar]]:
    """
    Corre el pipeline completo con el fixture y retorna
    (ticks_emitidos, barras_generadas).
    """
    cache  = BarCache(max_bars=500)
    clock  = BarClock(interval_secs=0.5)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=True)

    ticks_emitidos: list[EnrichedTick] = []
    barras:         list[OHLCVBar]     = []

    # Capturamos ticks post-clasificacion via un callback en el router.
    router.subscribe_symbol('GGAL', ['1m', '5m'], tick_size=0.01)
    router.on_bar(barras.append)

    if bar_writer_mgr:
        router.on_bar(bar_writer_mgr.write)

    cfg    = TickSourceConfig(source_id='csv', symbols=['GGAL'])
    source = CSVReplaySource(cfg, path=FIXTURE, speed=0.0)

    def on_tick(tick: EnrichedTick) -> None:
        ticks_emitidos.append(tick)
        if tick_writer_mgr:
            tick_writer_mgr.write(tick)
        router.route(tick)

    source.on_tick(on_tick)
    await source.connect()

    # Cerramos la ultima barra abierta.
    router.heartbeat_all(
        datetime(2024, 1, 15, 14, 20, 0, tzinfo=timezone.utc)
    )

    return ticks_emitidos, barras


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestPersistenceRoundTrip:

    @pytest.mark.asyncio
    async def test_ticks_se_escriben_en_csv(self, tmp_path):
        """Los ticks procesados se guardan en el CSV de ticks."""
        fm      = FileManager(tmp_path)
        tw_mgr  = TickWriterManager(fm, flush_every_n=1000)

        ticks, _ = await _run_pipeline(tick_writer_mgr=tw_mgr)
        tw_mgr.close_all()

        path = fm.tick_path('GGAL', FIXTURE_DATE)
        assert path.exists()
        rows = _read_csv(path)
        # Algunos ticks del fixture son invalidos y los filtra el TickFilter.
        assert len(rows) > 0
        assert len(rows) <= len(ticks)

    @pytest.mark.asyncio
    async def test_barras_se_escriben_en_csv(self, tmp_path):
        """Las barras cerradas se guardan en el CSV de barras."""
        fm     = FileManager(tmp_path)
        bw_mgr = BarWriterManager(fm, flush_every_n=1000)

        _, barras = await _run_pipeline(bar_writer_mgr=bw_mgr)
        bw_mgr.close_all()

        path_1m = fm.bar_path('GGAL', '1m', FIXTURE_DATE)
        assert path_1m.exists()
        rows = _read_csv(path_1m)
        assert len(rows) > 0

    @pytest.mark.asyncio
    async def test_ticks_csv_tiene_columnas_correctas(self, tmp_path):
        """El CSV de ticks tiene todos los campos requeridos."""
        fm     = FileManager(tmp_path)
        tw_mgr = TickWriterManager(fm, flush_every_n=1000)

        await _run_pipeline(tick_writer_mgr=tw_mgr)
        tw_mgr.close_all()

        path = fm.tick_path('GGAL', FIXTURE_DATE)
        rows = _read_csv(path)
        assert rows, 'CSV vacio'

        required = {'timestamp', 'symbol', 'price', 'size',
                    'aggressor_side', 'source'}
        assert required.issubset(rows[0].keys())

    @pytest.mark.asyncio
    async def test_barras_csv_tiene_columnas_order_flow(self, tmp_path):
        """El CSV de barras incluye los campos de order flow."""
        fm     = FileManager(tmp_path)
        bw_mgr = BarWriterManager(fm, flush_every_n=1000)

        await _run_pipeline(bar_writer_mgr=bw_mgr)
        bw_mgr.close_all()

        path = fm.bar_path('GGAL', '1m', FIXTURE_DATE)
        rows = _read_csv(path)
        assert rows, 'CSV vacio'

        of_fields = {'delta', 'cumulative_delta', 'buy_volume', 'sell_volume'}
        assert of_fields.issubset(rows[0].keys())

    @pytest.mark.asyncio
    async def test_replay_desde_csv_persistido(self, tmp_path):
        """
        Los ticks escritos por TickWriter pueden ser reproducidos
        por CSVReplaySource para backtesting.
        """
        fm     = FileManager(tmp_path)
        tw_mgr = TickWriterManager(fm, flush_every_n=1000)

        ticks_originales, _ = await _run_pipeline(tick_writer_mgr=tw_mgr)
        tw_mgr.close_all()

        # Ahora reproducimos los ticks desde el CSV persistido.
        csv_path = fm.tick_path('GGAL', FIXTURE_DATE)
        cfg      = TickSourceConfig(source_id='csv', symbols=['GGAL'])
        source   = CSVReplaySource(cfg, path=csv_path, speed=0.0)

        ticks_replay: list[EnrichedTick] = []
        source.on_tick(ticks_replay.append)
        await source.connect()

        assert len(ticks_replay) > 0
        # La cantidad de ticks debe ser igual.
        assert len(ticks_replay) == len(ticks_originales)
        # Los precios deben ser identicos en el mismo orden.
        for orig, replay in zip(ticks_originales, ticks_replay):
            assert orig.price  == replay.price
            assert orig.size   == replay.size
            assert orig.symbol == replay.symbol

    @pytest.mark.asyncio
    async def test_replay_preserva_aggressor_side(self, tmp_path):
        """
        El aggressor_side asignado por Lee-Ready se persiste y
        se recupera correctamente en el replay.
        """
        fm     = FileManager(tmp_path)
        tw_mgr = TickWriterManager(fm, flush_every_n=1000)

        ticks_orig, _ = await _run_pipeline(tick_writer_mgr=tw_mgr)
        tw_mgr.close_all()

        csv_path = fm.tick_path('GGAL', FIXTURE_DATE)
        cfg      = TickSourceConfig(source_id='csv', symbols=['GGAL'])
        source   = CSVReplaySource(cfg, path=csv_path, speed=0.0)

        ticks_replay: list[EnrichedTick] = []
        source.on_tick(ticks_replay.append)
        await source.connect()

        # El aggressor_side de cada tick debe preservarse.
        for orig, replay in zip(ticks_orig, ticks_replay):
            assert orig.aggressor_side == replay.aggressor_side

    @pytest.mark.asyncio
    async def test_total_rows_consistente(self, tmp_path):
        """El total de filas escritas coincide con el total reportado por los managers."""
        fm     = FileManager(tmp_path)
        tw_mgr = TickWriterManager(fm, flush_every_n=1000)
        bw_mgr = BarWriterManager(fm, flush_every_n=1000)

        ticks, _ = await _run_pipeline(tick_writer_mgr=tw_mgr, bar_writer_mgr=bw_mgr)
        tw_mgr.close_all()
        bw_mgr.close_all()

        # El manager debe reportar exactamente los ticks que emitio la fuente.
        assert tw_mgr.total_rows == len(ticks)
        assert bw_mgr.total_rows > 0

