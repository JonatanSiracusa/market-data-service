"""
Tests de YFinanceSource.
Todos los tests mockean yfinance.download para no hacer requests reales.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.contracts import OHLCVBar
from src.sources.base import TickSourceConfig
from src.sources.yfinance_source import YFinanceSource, _TF_TO_YF, _flatten_columns, _row_float

# ── Helpers ───────────────────────────────────────────────────────────────────

_CONFIG = TickSourceConfig(source_id='yfinance', symbols=['GGAL', 'YPFD'])


def _make_source(**kwargs) -> YFinanceSource:
    return YFinanceSource(_CONFIG, request_delay_s=0.0, **kwargs)


def _make_df(rows: list[dict]):
    """Construye un DataFrame de pandas con la forma que devuelve yfinance."""
    import pandas as pd

    if not rows:
        return pd.DataFrame()

    index = pd.to_datetime([r['ts'] for r in rows], utc=True)
    data  = {
        'Open':   [r['open']   for r in rows],
        'High':   [r['high']   for r in rows],
        'Low':    [r['low']    for r in rows],
        'Close':  [r['close']  for r in rows],
        'Volume': [r.get('volume', 0) for r in rows],
    }
    return pd.DataFrame(data, index=index)


_SAMPLE_ROWS = [
    {'ts': '2024-01-15T14:00:00Z', 'open': 285.0, 'high': 287.0,
     'low': 284.5, 'close': 286.0, 'volume': 500_000},
    {'ts': '2024-01-15T14:05:00Z', 'open': 286.0, 'high': 288.0,
     'low': 285.5, 'close': 287.5, 'volume': 350_000},
    {'ts': '2024-01-15T14:10:00Z', 'open': 287.5, 'high': 289.0,
     'low': 287.0, 'close': 288.0, 'volume': 420_000},
]


# ── Sufijo de simbolo ─────────────────────────────────────────────────────────

class TestSymbolSuffix:

    def test_agrega_sufijo_ba_por_defecto(self):
        source = _make_source()
        assert source._yf_symbol('GGAL') == 'GGAL.BA'

    def test_no_duplica_sufijo_si_ya_existe(self):
        source = _make_source()
        assert source._yf_symbol('GGAL.BA') == 'GGAL.BA'

    def test_sin_sufijo(self):
        source = _make_source(symbol_suffix='')
        assert source._yf_symbol('GGAL') == 'GGAL'

    def test_sufijo_personalizado(self):
        source = _make_source(symbol_suffix='.NYSE')
        assert source._yf_symbol('AAPL') == 'AAPL.NYSE'


# ── Conversion de DataFrame a OHLCVBar ───────────────────────────────────────

class TestDfToBars:

    def test_convierte_filas_correctamente(self):
        source = _make_source()
        df     = _make_df(_SAMPLE_ROWS)
        bars   = source._df_to_bars(df, 'GGAL', '5m')

        assert len(bars) == 3
        b = bars[0]
        assert b.symbol    == 'GGAL'
        assert b.timeframe == '5m'
        assert b.open      == 285.0
        assert b.high      == 287.0
        assert b.low       == 284.5
        assert b.close     == 286.0
        assert b.volume    == 500_000.0
        assert b.source    == 'yfinance'

    def test_timestamps_son_utc(self):
        source = _make_source()
        bars   = source._df_to_bars(_make_df(_SAMPLE_ROWS), 'GGAL', '5m')
        for bar in bars:
            assert bar.timestamp.tzinfo == timezone.utc

    def test_campos_order_flow_son_cero(self):
        """yfinance no provee order flow; todos esos campos deben ser 0."""
        source = _make_source()
        bars   = source._df_to_bars(_make_df(_SAMPLE_ROWS), 'GGAL', '5m')
        for bar in bars:
            assert bar.buy_volume       == 0.0
            assert bar.sell_volume      == 0.0
            assert bar.delta            == 0.0
            assert bar.cumulative_delta == 0.0
            assert bar.delta_high       == 0.0
            assert bar.delta_low        == 0.0
            assert bar.tick_count       == 0
            assert bar.is_gap           is False

    def test_df_vacio_retorna_lista_vacia(self):
        import pandas as pd
        source = _make_source()
        bars   = source._df_to_bars(pd.DataFrame(), 'GGAL', '5m')
        assert bars == []


# ── fetch_bars ────────────────────────────────────────────────────────────────

class TestFetchBars:

    @pytest.mark.asyncio
    async def test_retorna_barras_correctas(self):
        source = _make_source()
        start  = datetime(2024, 1, 15, tzinfo=timezone.utc)

        with patch('yfinance.download', return_value=_make_df(_SAMPLE_ROWS)):
            bars = await source.fetch_bars('GGAL', '5m', start)

        assert len(bars) == 3
        assert all(isinstance(b, OHLCVBar) for b in bars)

    @pytest.mark.asyncio
    async def test_usa_simbolo_con_sufijo(self):
        source = _make_source()
        start  = datetime(2024, 1, 15, tzinfo=timezone.utc)

        with patch('yfinance.download') as mock_dl:
            mock_dl.return_value = _make_df(_SAMPLE_ROWS)
            await source.fetch_bars('GGAL', '5m', start)

        call_args = mock_dl.call_args
        assert call_args[0][0] == 'GGAL.BA'

    @pytest.mark.asyncio
    async def test_usa_intervalo_yfinance_correcto(self):
        source = _make_source()
        start  = datetime(2024, 1, 15, tzinfo=timezone.utc)

        with patch('yfinance.download') as mock_dl:
            mock_dl.return_value = _make_df(_SAMPLE_ROWS)
            await source.fetch_bars('GGAL', '15m', start)

        assert mock_dl.call_args[1]['interval'] == '15m'

    @pytest.mark.asyncio
    async def test_timeframe_no_soportado_retorna_vacio(self):
        source = _make_source()
        start  = datetime(2024, 1, 15, tzinfo=timezone.utc)

        bars = await source.fetch_bars('GGAL', '15s', start)

        assert bars == []

    @pytest.mark.asyncio
    async def test_df_vacio_retorna_lista_vacia(self):
        import pandas as pd
        source = _make_source()
        start  = datetime(2024, 1, 15, tzinfo=timezone.utc)

        with patch('yfinance.download', return_value=pd.DataFrame()):
            bars = await source.fetch_bars('GGAL', '5m', start)

        assert bars == []


# ── warm_up_cache ─────────────────────────────────────────────────────────────

class TestWarmUpCache:

    @pytest.mark.asyncio
    async def test_carga_barras_en_cache(self):
        """warm_up_cache debe llamar a cache.push() por cada barra descargada."""
        from unittest.mock import AsyncMock

        source     = _make_source()
        mock_cache = MagicMock()

        with patch('yfinance.download', return_value=_make_df(_SAMPLE_ROWS)):
            await source.warm_up_cache(
                cache=mock_cache,
                symbols=['GGAL'],
                timeframes=['5m'],
                n_bars=200,
            )

        assert mock_cache.push.call_count == 3

    @pytest.mark.asyncio
    async def test_respeta_limite_n_bars(self):
        """Si hay mas barras que n_bars, solo carga las ultimas n_bars."""
        source     = _make_source()
        mock_cache = MagicMock()

        # Simulamos 10 barras pero pedimos n_bars=2.
        rows = [
            {'ts': f'2024-01-15T{14+i//60:02d}:{i%60:02d}:00Z',
             'open': 100.0, 'high': 101.0, 'low': 99.0, 'close': 100.5}
            for i in range(10)
        ]
        with patch('yfinance.download', return_value=_make_df(rows)):
            await source.warm_up_cache(
                cache=mock_cache,
                symbols=['GGAL'],
                timeframes=['5m'],
                n_bars=2,
            )

        assert mock_cache.push.call_count == 2

    @pytest.mark.asyncio
    async def test_ignora_timeframes_no_soportados(self):
        """Los timeframes que yfinance no soporta (15s, 30s) no generan requests."""
        source     = _make_source()
        mock_cache = MagicMock()

        with patch('yfinance.download') as mock_dl:
            mock_dl.return_value = _make_df([])
            await source.warm_up_cache(
                cache=mock_cache,
                symbols=['GGAL'],
                timeframes=['15s', '30s'],   # no soportados por yfinance
                n_bars=200,
            )

        mock_dl.assert_not_called()
        mock_cache.push.assert_not_called()

    @pytest.mark.asyncio
    async def test_itera_todos_los_pares_simbolo_timeframe(self):
        """Debe hacer un request por cada par (simbolo, timeframe)."""
        source     = _make_source()
        mock_cache = MagicMock()

        with patch('yfinance.download') as mock_dl:
            mock_dl.return_value = _make_df(_SAMPLE_ROWS)
            await source.warm_up_cache(
                cache=mock_cache,
                symbols=['GGAL', 'YPFD'],
                timeframes=['5m', '1h'],
                n_bars=200,
            )

        # 2 simbolos x 2 timeframes = 4 llamadas
        assert mock_dl.call_count == 4


# ── connect / disconnect ──────────────────────────────────────────────────────

class TestConnectDisconnect:

    @pytest.mark.asyncio
    async def test_connect_marca_running(self):
        source = _make_source()
        assert source.is_running is False
        await source.connect()
        assert source.is_running is True

    @pytest.mark.asyncio
    async def test_disconnect_marca_stopped(self):
        source = _make_source()
        await source.connect()
        await source.disconnect()
        assert source.is_running is False


# ── Tests MultiIndex (yfinance >= 0.2.40) ─────────────────────────────────────

class TestFlattenColumns:

    def test_columnas_simples_sin_cambio(self):
        import pandas as pd
        df = pd.DataFrame({'Open': [1.0], 'Close': [2.0]})
        result = _flatten_columns(df)
        assert list(result.columns) == ['Open', 'Close']

    def test_multiindex_se_aplana(self):
        import pandas as pd
        arrays  = [['Open', 'High', 'Low', 'Close', 'Volume'],
                   ['GGAL.BA', 'GGAL.BA', 'GGAL.BA', 'GGAL.BA', 'GGAL.BA']]
        mi      = pd.MultiIndex.from_arrays(arrays)
        df      = pd.DataFrame([[285.0, 287.0, 284.0, 286.0, 500_000]], columns=mi)
        result  = _flatten_columns(df)
        assert 'Open'   in result.columns
        assert 'Close'  in result.columns
        assert 'Volume' in result.columns
        # No deben quedar tuplas.
        for col in result.columns:
            assert isinstance(col, str)

    def test_df_vacio_con_multiindex(self):
        import pandas as pd
        arrays = [['Open', 'Close'], ['GGAL.BA', 'GGAL.BA']]
        mi     = pd.MultiIndex.from_arrays(arrays)
        df     = pd.DataFrame(columns=mi)
        result = _flatten_columns(df)
        assert list(result.columns) == ['Open', 'Close']


class TestRowFloat:

    def test_clave_primaria(self):
        row = {'Open': 285.0, 'open': 284.0}
        assert _row_float(row, 'Open') == 285.0

    def test_clave_alternativa(self):
        row = {'open': 284.0}
        assert _row_float(row, 'Open', 'open') == 284.0

    def test_nan_retorna_none(self):
        import math
        row = {'Open': float('nan')}
        assert _row_float(row, 'Open') is None

    def test_clave_ausente_retorna_none(self):
        assert _row_float({}, 'Open') is None


class TestDfToBarsMultiIndex:
    """Verifica que _df_to_bars funciona con DataFrames MultiIndex."""

    def test_multiindex_se_parsea_correctamente(self):
        import pandas as pd

        arrays = [['Open', 'High', 'Low', 'Close', 'Volume'],
                  ['GGAL.BA'] * 5]
        mi     = pd.MultiIndex.from_arrays(arrays)
        index  = pd.to_datetime(['2024-01-15T14:00:00Z'], utc=True)
        df     = pd.DataFrame(
            [[285.0, 287.0, 284.0, 286.0, 500_000]],
            index=index, columns=mi,
        )

        source = _make_source()
        bars   = source._df_to_bars(df, 'GGAL', '5m')

        assert len(bars) == 1
        assert bars[0].open   == 285.0
        assert bars[0].high   == 287.0
        assert bars[0].low    == 284.0
        assert bars[0].close  == 286.0
        assert bars[0].volume == 500_000.0


# ── Tests fetch_and_persist ───────────────────────────────────────────────────

class TestFetchAndPersist:

    @pytest.mark.asyncio
    async def test_persiste_barras_descargadas(self):
        source     = _make_source()
        mock_writer = MagicMock()
        start      = datetime(2024, 1, 15, tzinfo=timezone.utc)

        with patch('yfinance.download', return_value=_make_df(_SAMPLE_ROWS)):
            bars = await source.fetch_and_persist(
                symbol='GGAL', timeframe='5m',
                start=start, bar_writer=mock_writer,
            )

        assert len(bars) == 3
        assert mock_writer.write.call_count == 3
        mock_writer.flush_all.assert_called_once()

    @pytest.mark.asyncio
    async def test_sin_barras_no_llama_flush(self):
        import pandas as pd
        source      = _make_source()
        mock_writer = MagicMock()
        start       = datetime(2024, 1, 15, tzinfo=timezone.utc)

        with patch('yfinance.download', return_value=pd.DataFrame()):
            await source.fetch_and_persist(
                symbol='GGAL', timeframe='5m',
                start=start, bar_writer=mock_writer,
            )

        mock_writer.write.assert_not_called()
        mock_writer.flush_all.assert_not_called()


