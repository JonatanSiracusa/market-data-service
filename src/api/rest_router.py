"""
Endpoints REST del MDS.

GET  /health
GET  /sources
GET  /symbols
GET  /bars/{symbol}/{tf}/latest
GET  /bars/{symbol}/{tf}/last/{n}
GET  /bars/{symbol}/{tf}/before/{date}
POST /subscriptions
"""

from __future__ import annotations

import asyncio
import tempfile
import time
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from src.contracts import MDS_CONTRACT_VERSION
from src.api.schemas import (
    BarResponse,
    HealthResponse,
    SourceStatusResponse,
    SymbolInfo,
    SubscriptionResponse,
)

if TYPE_CHECKING:
    from src.core.bar_cache import BarCache
    from src.core.tick_router import TickRouter
    from src.monitoring.health import HealthMonitor
    from src.monitoring.metrics import MDSMetrics

logger = logging.getLogger(__name__)

router = APIRouter()

_bar_cache:   'BarCache | None'       = None
_tick_router: 'TickRouter | None'     = None
_health:      'HealthMonitor | None'  = None
_metrics:     'MDSMetrics | None'     = None
_start_time:  float                   = time.monotonic()


def init_router(
    bar_cache:   'BarCache',
    tick_router: 'TickRouter',
    health:      'HealthMonitor | None' = None,
    metrics:     'MDSMetrics | None'    = None,
) -> None:
    global _bar_cache, _tick_router, _health, _metrics, _start_time
    _bar_cache   = bar_cache
    _tick_router = tick_router
    _health      = health
    _metrics     = metrics
    _start_time  = time.monotonic()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_cache() -> 'BarCache':
    if _bar_cache is None:
        raise HTTPException(status_code=503, detail='Cache no inicializado')
    return _bar_cache


def _bar_to_response(bar) -> BarResponse:
    return BarResponse(
        symbol=bar.symbol,
        tf=bar.timeframe,
        ts=bar.timestamp.isoformat(),
        src=bar.source,
        open=bar.open,
        high=bar.high,
        low=bar.low,
        close=bar.close,
        volume=bar.volume,
        buy_volume=bar.buy_volume,
        sell_volume=bar.sell_volume,
        delta=bar.delta,
        cumulative_delta=bar.cumulative_delta,
        delta_high=bar.delta_high,
        delta_low=bar.delta_low,
        tick_count=bar.tick_count,
        is_gap=bar.is_gap,
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get('/health', response_model=HealthResponse)
async def health() -> HealthResponse:
    """Estado global del servicio y sus fuentes."""
    if _health is not None:
        sources = [
            SourceStatusResponse(
                source_id=h.source_id,
                status=h.status,
                last_tick_at=h.last_tick_wall.isoformat() if h.last_tick_wall else None,
                ticks_total=h.ticks_total,
                errors_total=h.errors_total,
            )
            for h in _health.get_all()
        ]
        status     = _health.overall_status
        uptime     = _health.uptime_secs
    else:
        sources = []
        status  = 'starting'
        uptime  = round(time.monotonic() - _start_time, 1)

    symbols_active = 0
    if _tick_router:
        symbols_active = len(getattr(_tick_router, '_builders', {}))

    return HealthResponse(
        status=status,
        version=MDS_CONTRACT_VERSION,
        sources=sources,
        symbols_active=symbols_active,
        uptime_secs=uptime,
    )


@router.get('/sources', response_model=list[SourceStatusResponse])
async def sources() -> list[SourceStatusResponse]:
    """Estado de cada fuente de datos activa."""
    if _health is None:
        return []
    return [
        SourceStatusResponse(
            source_id=h.source_id,
            status=h.status,
            last_tick_at=h.last_tick_wall.isoformat() if h.last_tick_wall else None,
            ticks_total=h.ticks_total,
            errors_total=h.errors_total,
        )
        for h in _health.get_all()
    ]


@router.get('/symbols', response_model=list[SymbolInfo])
async def symbols() -> list[SymbolInfo]:
    """Simbolos activos y sus timeframes."""
    if _tick_router is None:
        return []

    result = []
    for sym, builders in getattr(_tick_router, '_bars', {}).items():
        result.append(SymbolInfo(
            symbol=sym,
            timeframes=sorted(builders.keys()),
            source='etrade_ar',
        ))
    return result


@router.get('/bars/{symbol}/{tf}/latest', response_model=BarResponse)
async def bar_latest(symbol: str, tf: str) -> BarResponse:
    """Ultima barra cerrada para un simbolo y timeframe."""
    cache = _get_cache()
    bar   = cache.latest(symbol.upper(), tf)
    if bar is None:
        raise HTTPException(
            status_code=404,
            detail=f'Sin barras para {symbol.upper()}/{tf}',
        )
    return _bar_to_response(bar)


@router.get('/bars/{symbol}/{tf}/last/{n}', response_model=list[BarResponse])
async def bar_last_n(symbol: str, tf: str, n: int) -> list[BarResponse]:
    """Ultimas N barras cerradas."""
    if n < 1 or n > 1000:
        raise HTTPException(
            status_code=422,
            detail='n debe estar entre 1 y 1000',
        )
    cache = _get_cache()
    bars  = cache.last_n(symbol.upper(), tf, n)
    if not bars:
        raise HTTPException(
            status_code=404,
            detail=f'Sin barras para {symbol.upper()}/{tf}',
        )
    return [_bar_to_response(b) for b in bars]


@router.get('/bars/{symbol}/{tf}/before/{date}')
async def bars_before_date(
    symbol: str,
    tf:     str,
    date:   str,
    n:      int = Query(default=100, ge=1, le=500),
) -> list[BarResponse]:
    """
    Retorna las ultimas N barras ANTERIORES a la fecha indicada.
    Usa yfinance para obtener datos historicos — ideal para cargar contexto
    antes de arrancar un replay sin contaminar el chart con datos del dia en curso.

    date: formato YYYY-MM-DD
    """
    try:
        end_dt = datetime.strptime(date, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(status_code=422, detail=f'Formato de fecha invalido: {date}. Usar YYYY-MM-DD')

    # Calculamos cuantos dias hacia atras pedir segun el timeframe.
    _DAYS_BACK = {
        '1m': 7, '3m': 7, '5m': 14, '10m': 14,
        '15m': 30, '30m': 60, '1h': 90, '2h': 90,
        '4h': 90, '1d': 365,
    }
    days_back = _DAYS_BACK.get(tf, 30)
    start_dt  = end_dt - timedelta(days=days_back)

    try:
        from src.sources.yfinance_source import YFinanceSource
        from src.sources.base import TickSourceConfig

        cfg = TickSourceConfig(source_id='yfinance_context', symbols=[symbol.upper()])
        yf  = YFinanceSource(cfg)
        await yf.connect()
        bars = await yf.fetch_bars(symbol.upper(), tf, start=start_dt, end=end_dt)

        if not bars:
            return []

        # Retornamos las ultimas N
        return [_bar_to_response(b) for b in bars[-n:]]

    except ImportError:
        raise HTTPException(status_code=503, detail='yfinance no instalado')
    except Exception as exc:
        logger.warning('bars_before_date error: %s', exc)
        raise HTTPException(status_code=503, detail=f'Error al obtener datos historicos: {exc}')


@router.post('/subscriptions', response_model=SubscriptionResponse)
async def add_subscription(
    symbol:     str,
    timeframes: list[str] = Query(default=['1m']),
) -> SubscriptionResponse:
    """
    Agrega un simbolo/timeframes en caliente al TickRouter.
    """
    if _tick_router is None:
        raise HTTPException(status_code=503, detail='TickRouter no inicializado')

    sym = symbol.upper()
    _tick_router.subscribe_symbol(sym, timeframes)

    return SubscriptionResponse(
        symbol=sym,
        timeframes=timeframes,
        created=True,
    )
async def add_subscription(
    symbol:     str,
    timeframes: list[str] = Query(default=['1m']),
) -> SubscriptionResponse:
    """
    Agrega un simbolo/timeframes en caliente al TickRouter.
    """
    if _tick_router is None:
        raise HTTPException(status_code=503, detail='TickRouter no inicializado')

    sym = symbol.upper()
    _tick_router.subscribe_symbol(sym, timeframes)

    return SubscriptionResponse(
        symbol=sym,
        timeframes=timeframes,
        created=True,
    )


@router.get('/vp/{symbol}/{tf}')
async def volume_profile_png(
    symbol:    str,
    tf:        str,
    date:      str | None = Query(default=None,
                   description='YYYY-MM-DD. Default: hoy.'),
    tick_size: float | None = Query(default=None, description='Tamanio de nivel. Default: auto-calculado.'),
) -> FileResponse:
    """
    Genera el Volume Profile de la sesion y lo devuelve como PNG descargable.

    Fuente: data/footprint/{symbol}/{tf}/{date}.csv
    Fallback: data/bars/{symbol}/{tf}/{date}.csv
    Guardado en: data/vp/{symbol}/vp_{date}_{tf}.png
    """
    import asyncio
    from datetime import date as date_cls

    sym      = symbol.upper()
    date_str = date or date_cls.today().isoformat()
    data_dir = Path('data')

    def _generate() -> Path:
        import sys
        sys.path.insert(0, str(Path(__file__).parent.parent.parent / 'scripts'))
        from volume_profile import (
            build_from_ticks_csv, build_from_footprint_csv,
            build_from_bars_csv, plot_profile,
        )

        # Cadena de fuentes: ticks (mas preciso) → footprint → barras
        vp = None
        try:
            vp = build_from_ticks_csv(sym, date_str, data_dir, tick_size)
        except (FileNotFoundError, ValueError):
            pass

        if vp is None:
            try:
                vp = build_from_footprint_csv(sym, date_str, tf, data_dir, tick_size)
            except (FileNotFoundError, ValueError):
                pass

        if vp is None:
            try:
                vp = build_from_bars_csv(sym, date_str, tf, data_dir, tick_size)
            except (FileNotFoundError, ValueError):
                raise HTTPException(
                    status_code=404,
                    detail=(f'Sin datos para {sym}/{date_str}. '
                            f'Verificar data/ticks/, data/footprint/ o data/bars/.'),
                )

        vp_dir = data_dir / 'vp' / sym
        vp_dir.mkdir(parents=True, exist_ok=True)
        out = vp_dir / f'vp_{date_str}_{tf}.png'
        plot_profile(vp, save_path=out, show=False)
        return out

    try:
        out_path = await asyncio.get_event_loop().run_in_executor(None, _generate)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception('Error generando VP para %s/%s/%s', sym, tf, date_str)
        raise HTTPException(status_code=500, detail=str(exc))

    filename = f'vp_{sym}_{date_str}_{tf}.png'
    return FileResponse(
        path=str(out_path),
        media_type='image/png',
        filename=filename,
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )

