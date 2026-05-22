"""
Fuente de datos historicos usando yfinance.

Casos de uso:
    1. Warm-up del BarCache al arrancar el MDS (ultimas N barras por simbolo/tf).
    2. Consultas historicas via REST (/bars/historical).
    3. Datos diarios (1d) para el nivel macro del detector de regimenes.

NO se usa para streaming en tiempo real.
yfinance no tiene rate limits documentados oficialmente; usamos un delay
configurable entre requests para evitar bloqueos.

Simbolos del MERV: yfinance requiere el sufijo '.BA' (ej: 'GGAL.BA').
Esta clase lo agrega automaticamente segun la config.
[VERIFICAR YFINANCE] Confirmar que el sufijo siga siendo '.BA' y que los
timeframes intradiarios sigan disponibles para tickers argentinos.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from src.contracts import (
    MDS_CONTRACT_VERSION,
    TIMEFRAME_SECONDS,
    OHLCVBar,
)
from src.sources.base import TickSource, TickSourceConfig

logger = logging.getLogger(__name__)

# Mapa de timeframes del MDS a los intervalos que acepta yfinance.
# [VERIFICAR YFINANCE] estos strings pueden cambiar entre versiones.
_TF_TO_YF: dict[str, str] = {
    '1m':   '1m',
    '3m':   '2m',    # yfinance no tiene 3m — usamos 2m como aproximacion [VERIFICAR YFINANCE]
    '5m':   '5m',
    '10m':  '15m',   # yfinance no tiene 10m [VERIFICAR YFINANCE]
    '15m':  '15m',
    '30m':  '30m',
    '1h':   '1h',
    '2h':   '1h',    # yfinance no tiene 2h — agregamos manualmente [VERIFICAR YFINANCE]
    '3h':   '1h',
    '4h':   '1h',
    '1d':   '1d',
}

# Maxima ventana historica disponible en yfinance por intervalo.
# Intradiario tiene restricciones mas estrictas. [VERIFICAR YFINANCE]
_MAX_LOOKBACK_DAYS: dict[str, int] = {
    '1m':   7,
    '5m':   60,
    '15m':  60,
    '30m':  60,
    '1h':   730,
    '1d':   36500,   # ~100 anios
}


class YFinanceSource(TickSource):
    """
    Fuente de barras historicas desde yfinance.

    Esta clase no implementa streaming (connect() no hace nada util en tiempo real).
    Sus metodos utiles son fetch_bars() y warm_up_cache().

    connect() / disconnect() existen para cumplir con la interfaz TickSource,
    pero no emiten ticks: yfinance retorna barras, no ticks individuales.
    Las barras se exponen directamente como OHLCVBar.
    """

    def __init__(
        self,
        config:         TickSourceConfig,
        symbol_suffix:  str   = '.BA',        # sufijo para tickers del MERV
        request_delay_s: float = 1.0,         # delay entre llamadas a yfinance
    ) -> None:
        super().__init__(config)
        self._suffix        = symbol_suffix
        self._request_delay = request_delay_s

    # ── Interfaz TickSource (minimal para cumplir el contrato) ────────────────

    async def connect(self) -> None:
        """
        No implementa streaming. Solo marca la fuente como activa.
        Usar fetch_bars() o warm_up_cache() para obtener datos.
        """
        self._running = True
        logger.info('YFinanceSource activa (no hace streaming en tiempo real)')

    async def disconnect(self) -> None:
        self._running = False

    # ── API especifica de esta fuente ─────────────────────────────────────────

    async def fetch_bars(
        self,
        symbol:    str,
        timeframe: str,
        start:     datetime,
        end:       Optional[datetime] = None,
    ) -> list[OHLCVBar]:
        """
        Descarga barras historicas de yfinance para un simbolo y timeframe.

        Los campos de order flow (buy_volume, sell_volume, delta, etc.)
        quedan en 0.0 porque yfinance no provee esa informacion.

        Retorna lista vacia si yfinance no devuelve datos o si el timeframe
        no esta soportado.
        """
        if timeframe not in _TF_TO_YF:
            logger.warning('Timeframe %s no soportado por yfinance', timeframe)
            return []

        yf_symbol   = self._yf_symbol(symbol)
        yf_interval = _TF_TO_YF[timeframe]
        end         = end or datetime.now(tz=timezone.utc)

        try:
            import yfinance as yf
        except ImportError:
            raise ImportError('Instalar yfinance: pip install yfinance')

        logger.debug(
            'Descargando %s %s (%s) desde %s hasta %s',
            yf_symbol, timeframe, yf_interval, start.date(), end.date(),
        )

        # yfinance es sincrono — lo corremos en un executor para no bloquear
        # el event loop.
        loop = asyncio.get_event_loop()
        df   = await loop.run_in_executor(
            None,
            lambda: yf.download(
                yf_symbol,
                start=start,
                end=end,
                interval=yf_interval,
                progress=False,
                auto_adjust=True,   # ajusta precios por splits y dividendos
            ),
        )

        if df is None or df.empty:
            logger.warning('yfinance no retorno datos para %s %s', yf_symbol, timeframe)
            return []

        bars = self._df_to_bars(df, symbol, timeframe)
        logger.info(
            'yfinance: %d barras descargadas para %s %s', len(bars), symbol, timeframe,
        )

        # Respetamos el delay para no saturar la API.
        await asyncio.sleep(self._request_delay)
        return bars

    async def warm_up_cache(
        self,
        cache,              # BarCache — evitamos importacion circular con el tipo
        symbols:    list[str],
        timeframes: list[str],
        n_bars:     int = 200,
    ) -> None:
        """
        Precarga el BarCache con las ultimas n_bars barras de yfinance.
        Llamado al arrancar el servicio antes de iniciar el streaming DDE.

        Itera todos los pares (simbolo, timeframe) indicados en config.
        """
        for symbol in symbols:
            for tf in timeframes:
                if tf not in _TF_TO_YF:
                    continue

                lookback_days = self._lookback_days_for(tf, n_bars)
                start = datetime.now(tz=timezone.utc) - timedelta(days=lookback_days)

                bars = await self.fetch_bars(symbol, tf, start)

                # Solo cargamos las ultimas n_bars.
                for bar in bars[-n_bars:]:
                    cache.push(bar)

                logger.info(
                    'Warm-up: %d barras cargadas en cache para %s %s',
                    min(len(bars), n_bars), symbol, tf,
                )

    # ── Helpers internos ──────────────────────────────────────────────────────

    def _yf_symbol(self, symbol: str) -> str:
        """Agrega el sufijo de mercado al ticker si no lo tiene."""
        if self._suffix and not symbol.endswith(self._suffix):
            return symbol + self._suffix
        return symbol

    def _df_to_bars(self, df, symbol: str, timeframe: str) -> list[OHLCVBar]:
        """
        Convierte un DataFrame de yfinance a lista de OHLCVBar.

        Maneja dos formatos de columnas:
        - Simple:     df['Open']               — yfinance < 0.2.40 aprox.
        - MultiIndex: df[('Open', 'GGAL.BA')]  — yfinance >= 0.2.40
          [VERIFICAR YFINANCE] el formato exacto puede cambiar entre versiones.
        """
        bars: list[OHLCVBar] = []

        # Normalizamos columnas MultiIndex a nombres simples.
        df = _flatten_columns(df)

        for ts_raw, row in df.iterrows():
            try:
                ts = _to_utc(ts_raw)

                open_  = _row_float(row, 'Open',   'open')
                high   = _row_float(row, 'High',   'high')
                low    = _row_float(row, 'Low',    'low')
                close  = _row_float(row, 'Close',  'close')
                volume = _row_float(row, 'Volume', 'volume') or 0.0

                if any(v is None for v in (open_, high, low, close)):
                    logger.debug('Fila de yfinance con OHLC incompleto, ignorada: %s', ts)
                    continue

                bar = OHLCVBar(
                    symbol=symbol,
                    timeframe=timeframe,
                    timestamp=ts,
                    open=open_,
                    high=high,
                    low=low,
                    close=close,
                    volume=volume,
                    buy_volume=0.0,
                    sell_volume=0.0,
                    delta=0.0,
                    cumulative_delta=0.0,
                    delta_high=0.0,
                    delta_low=0.0,
                    tick_count=0,
                    is_gap=False,
                    source='yfinance',
                )
                bars.append(bar)

            except Exception:
                logger.warning(
                    'No se pudo convertir fila de yfinance: %s', row, exc_info=True,
                )

        return bars

    async def fetch_and_persist(
        self,
        symbol:       str,
        timeframe:    str,
        start:        datetime,
        bar_writer,                    # BarWriterManager — evitamos import circular
        end:          Optional[datetime] = None,
    ) -> list[OHLCVBar]:
        """
        Descarga barras de yfinance y las persiste en CSV via bar_writer.
        Util para guardar el warm-up historico sin depender de red en reinicios.
        """
        bars = await self.fetch_bars(symbol, timeframe, start, end)
        for bar in bars:
            bar_writer.write(bar)
        if bars:
            bar_writer.flush_all()
            logger.info(
                'fetch_and_persist: %d barras persistidas para %s %s',
                len(bars), symbol, timeframe,
            )
        return bars

    def _lookback_days_for(self, timeframe: str, n_bars: int) -> int:
        """
        Estima cuantos dias de historia necesitamos para obtener n_bars
        de un timeframe dado. Multiplica por 2 para compensar dias sin mercado.
        """
        tf_secs  = TIMEFRAME_SECONDS.get(timeframe, 300)
        tf_days  = tf_secs / 86400
        needed   = tf_days * n_bars * 2          # factor 2 por dias de mercado
        limit    = _MAX_LOOKBACK_DAYS.get(
            _TF_TO_YF.get(timeframe, '1d'), 36500
        )
        return int(min(max(needed, 1), limit))


def _to_utc(ts) -> datetime:
    """Convierte un timestamp de pandas a datetime UTC."""
    import pandas as pd

    if isinstance(ts, pd.Timestamp):
        dt = ts.to_pydatetime()
    else:
        dt = ts

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _flatten_columns(df) -> object:
    """
    Normaliza columnas MultiIndex de yfinance a nombres simples.

    yfinance >= 0.2.40 devuelve columnas con dos niveles:
        ('Open', 'GGAL.BA'), ('High', 'GGAL.BA'), ...

    Las aplastamos al primer nivel para que el codigo de parseo
    funcione igual independientemente de la version de yfinance.
    [VERIFICAR YFINANCE] confirmar el formato en la version instalada.
    """
    import pandas as pd

    if not isinstance(df.columns, pd.MultiIndex):
        return df

    # Tomamos el primer nivel (Open, High, Low, Close, Volume).
    df = df.copy()
    df.columns = [col[0] if isinstance(col, tuple) else col for col in df.columns]
    return df


def _row_float(row, *keys: str) -> Optional[float]:
    """
    Lee un valor float de una fila de DataFrame probando multiples nombres de columna.
    Retorna None si ninguna clave existe o el valor no es numerico.
    """
    import math

    for key in keys:
        try:
            val = row[key]
            if val is None:
                continue
            f = float(val)
            if math.isnan(f) or math.isinf(f):
                continue
            return f
        except (KeyError, TypeError, ValueError):
            continue
    return None

