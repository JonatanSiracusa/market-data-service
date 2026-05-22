"""
Entry point del Market Data Service.

Conecta todos los componentes en el orden correcto:
    1. Nucleo: BarCache, BarClock, TickRouter
    2. WebSocketManager
    3. Persistencia CSV
    4. Warm-up yfinance (pre-carga el cache con barras historicas)
    5. ETradeARSource (fuente de ticks en tiempo real)
    6. FastAPI app con WebSocket + REST
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from src.config import load_config
from src.contracts import MDS_CONTRACT_VERSION
from src.core.bar_cache    import BarCache
from src.core.bar_clock    import BarClock
from src.core.tick_router  import TickRouter
from src.api.ws_manager    import WebSocketManager
from src.api.rest_router   import router as rest_router, init_router
from src.monitoring.health  import HealthMonitor
from src.monitoring.metrics import MDSMetrics
from src.persistence.file_manager       import FileManager
from src.persistence.tick_writer        import TickWriterManager
from src.persistence.bar_writer         import BarWriterManager
from src.persistence.orderflow_writer   import OrderFlowWriterManager
from src.persistence.footprint_writer   import FootprintWriterManager

logger = logging.getLogger(__name__)


# -- Estado global ------------------------------------------------------------

class AppState:
    cache:      BarCache
    clock:      BarClock
    router:     TickRouter
    ws_manager: WebSocketManager
    health:     HealthMonitor
    metrics:    MDSMetrics
    source:     object = None              # ETradeARSource cuando esta activa
    source_task: Optional[asyncio.Task] = None
    clock_task:  Optional[asyncio.Task] = None
    stale_task:  Optional[asyncio.Task] = None
    tick_writer: Optional[TickWriterManager]      = None
    bar_writer:  Optional[BarWriterManager]       = None
    of_writer:   Optional[OrderFlowWriterManager] = None
    fp_writer:   Optional[FootprintWriterManager] = None


# -- Monitor de stale ---------------------------------------------------------

async def _stale_monitor(health: HealthMonitor, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        health.check_stale()


# -- Warm-up yfinance ---------------------------------------------------------

# Timeframes con delay en yfinance — solo cargar hasta ayer al cierre.
# Para 4h, 1d el delay no es apreciable en el chart.
_DELAYED_TIMEFRAMES = {'1m', '5m', '10m', '15m', '30m', '1h', '2h'}

async def _warmup_yfinance(cfg, router: TickRouter, health: HealthMonitor) -> None:
    """
    Pre-carga el BarCache con barras historicas de yfinance.

    Para timeframes menores a 4h, yfinance entrega datos con 15-20 minutos
    de delay para activos del MERV. Para evitar mostrar barras retrasadas
    o con gaps, solo cargamos datos hasta el cierre de ayer (00:00 UTC de hoy).
    Para 4h y 1d el delay no afecta visualmente — se carga hasta ahora.
    """
    if not cfg.yfinance.enabled or not cfg.symbols:
        return

    try:
        from src.sources.yfinance_source import YFinanceSource
        from src.sources.base import TickSourceConfig

        yf_cfg = TickSourceConfig(
            source_id='yfinance',
            symbols=[s.symbol for s in cfg.symbols],
        )
        yf = YFinanceSource(
            yf_cfg,
            symbol_suffix=cfg.yfinance.symbol_suffix,
            request_delay_s=cfg.yfinance.request_delay_s,
        )
        await yf.connect()

        WF_TIMEFRAMES = {'1m', '5m', '15m', '30m', '1h', '1d'}

        # Fin del dia de ayer (00:00 UTC de hoy) para TF con delay.
        now       = datetime.now(tz=timezone.utc)
        end_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start     = end_today - timedelta(days=5)   # 5 dias de contexto

        for sym_cfg in cfg.symbols:
            for tf in sym_cfg.timeframes:
                if tf not in WF_TIMEFRAMES:
                    continue
                try:
                    # Para TF con delay, pedimos solo hasta el cierre de ayer.
                    # Para 4h y 1d, pedimos hasta ahora.
                    end = end_today if tf in _DELAYED_TIMEFRAMES else now
                    bars = await yf.fetch_bars(sym_cfg.symbol, tf, start,
                                               end=end)
                    for bar in bars[-cfg.yfinance.warm_up_bars:]:
                        router._cache.push(bar)
                    if bars:
                        logger.info(
                            'Warm-up yfinance: %d barras %s/%s (hasta %s)',
                            len(bars[-cfg.yfinance.warm_up_bars:]),
                            sym_cfg.symbol, tf,
                            end.strftime('%Y-%m-%d %H:%M UTC'),
                        )
                except Exception as exc:
                    logger.warning(
                        'Warm-up yfinance fallo para %s/%s: %s',
                        sym_cfg.symbol, tf, exc,
                    )

        health.on_connected('yfinance')
        logger.info('Warm-up yfinance completado.')

    except Exception as exc:
        logger.warning('Warm-up yfinance no disponible: %s', exc)

        health.on_connected('yfinance')
        logger.info('Warm-up yfinance completado.')

    except Exception as exc:
        logger.warning('Warm-up yfinance no disponible: %s', exc)


# -- Tarea de la fuente DDE con reconexion ------------------------------------

async def _run_source_with_reconnect(
    source,
    health:     HealthMonitor,
    metrics:    MDSMetrics,
    max_retries: int   = 20,
    base_delay:  float = 5.0,
) -> None:
    """
    Corre la fuente con reconexion automatica ante fallas.
    El delay crece exponencialmente hasta 5 minutos.
    """
    attempt = 0
    source_id = source.config.source_id

    while True:
        try:
            health.on_connected(source_id)
            logger.info('Fuente %s conectando...', source_id)
            await source.connect()
            # connect() retorno normalmente — desconexion limpia
            logger.info('Fuente %s desconectada limpiamente.', source_id)
            break
        except asyncio.CancelledError:
            logger.info('Fuente %s cancelada.', source_id)
            break
        except Exception as exc:
            attempt += 1
            if attempt > max_retries:
                logger.critical(
                    'Fuente %s fallo %d veces. Abandonando.',
                    source_id, max_retries,
                )
                health.on_error(source_id, f'Max reintentos ({max_retries})')
                break

            delay = min(base_delay * (2 ** (attempt - 1)), 300.0)
            health.on_disconnected(source_id, str(exc))
            metrics.tick_received.__module__  # solo para keepalive
            logger.error(
                'Fuente %s fallo (intento %d): %s. Reconectando en %.0fs...',
                source_id, attempt, exc, delay,
            )
            await asyncio.sleep(delay)


# -- Lifespan -----------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = load_config()

    logging.basicConfig(
        level=getattr(logging, cfg.logging.level),
        format=cfg.logging.format,
    )
    logger.info('MDS v%s arrancando...', MDS_CONTRACT_VERSION)
    logger.info('Plataforma: %s', platform.system())

    state = AppState()
    state.health  = HealthMonitor(stale_secs=cfg.monitoring.stale_secs)
    state.metrics = MDSMetrics()

    # Nucleo.
    state.cache  = BarCache(max_bars=cfg.bar_builder.cache_size)
    state.clock  = BarClock(interval_secs=cfg.bar_clock.interval_secs)
    state.router = TickRouter(
        bar_cache=state.cache,
        bar_clock=state.clock,
        fill_gaps=cfg.bar_builder.fill_gaps,
    )

    # WebSocket manager.
    state.ws_manager = WebSocketManager(
        cache=state.cache,
        queue_size=cfg.server.ws_queue_size,
        initial_bars=cfg.server.initial_bars,
    )

    from src.core.divergence_detector import DivergenceRegistry
    _div_registry = DivergenceRegistry(window=20, min_price_move=0.0, min_delta_move=0.0)

    def on_bar_with_metrics(bar):
        state.ws_manager.on_bar(bar)
        state.metrics.bar_emitted(bar.symbol, bar.timeframe, bar.is_gap)
        # Divergencias
        divs = _div_registry.update(bar)
        for d in divs:
            state.ws_manager.on_divergence(d)

    state.router.on_bar(on_bar_with_metrics)
    state.router.on_footprint(state.ws_manager.on_footprint)
    state.router.on_book(state.ws_manager.on_book)
    state.router.on_tick(state.ws_manager.on_tick)

    # Persistencia CSV.
    if cfg.persistence.enabled:
        fm = FileManager(cfg.persistence.base_path)

        state.tick_writer = TickWriterManager(
            fm,
            flush_every_n=cfg.persistence.tick_flush_n,
            flush_every_s=cfg.persistence.tick_flush_s,
        )
        state.bar_writer = BarWriterManager(
            fm,
            flush_every_n=cfg.persistence.bar_flush_n,
            flush_every_s=cfg.persistence.bar_flush_s,
        )
        state.of_writer = OrderFlowWriterManager(
            fm,
            flush_every_n=cfg.persistence.bar_flush_n,
            flush_every_s=cfg.persistence.bar_flush_s,
        )
        state.fp_writer = FootprintWriterManager(
            fm,
            flush_every_n=cfg.persistence.bar_flush_n,
            flush_every_s=cfg.persistence.bar_flush_s,
        )

        # TICK: router emite el tick clasificado via on_tick callback.
        state.router.on_tick(state.tick_writer.write)

        # BARRAS + ORDERFLOW + FOOTPRINT.
        state.router.on_bar(state.bar_writer.write)
        state.router.on_bar(state.of_writer.write)
        state.router.on_footprint(state.fp_writer.write)

        logger.info('Persistencia CSV habilitada en: %s', cfg.persistence.base_path)

    # Suscribimos simbolos desde symbols.yaml.
    symbols = cfg.symbols or []
    if symbols:
        for sym_cfg in symbols:
            state.router.subscribe_symbol(
                sym_cfg.symbol,
                sym_cfg.timeframes,
                tick_size=sym_cfg.tick_size,
            )
            logger.info('Simbolo: %s %s', sym_cfg.symbol, sym_cfg.timeframes)
    else:
        logger.warning('symbols.yaml sin simbolos — usando defaults')
        for sym, tfs in [('GGAL', ['1m', '5m', '15m', '30m']),
                         ('YPFD', ['1m', '5m', '30m'])]:
            state.router.subscribe_symbol(sym, tfs, tick_size=0.01)

    # REST router.
    init_router(
        bar_cache=state.cache,
        tick_router=state.router,
        health=state.health,
        metrics=state.metrics,
    )

    replay_mode = os.environ.get('MDS_REPLAY_MODE') == '1'

    # BarClock + monitor de stale.
    # En modo replay NO arrancamos el BarClock: los ticks del replay vienen del pasado
    # y now >= period_end es SIEMPRE verdadero, lo que cierra una barra en cada
    # heartbeat (cada 0.5s) en lugar de cada minuto. En replay, las barras se cierran
    # correctamente cuando un tick del siguiente periodo llega via BarBuilder.update().
    if not replay_mode:
        state.clock_task = asyncio.create_task(state.clock.run(), name='BarClock')
        logger.info('BarClock arrancado (intervalo: %.1fs)', cfg.bar_clock.interval_secs)
    else:
        logger.info('BarClock desactivado — modo replay (barras cierran por timestamps de ticks)')
    state.stale_task = asyncio.create_task(
        _stale_monitor(state.health, cfg.monitoring.stale_check_secs),
        name='StaleMonitor',
    )

    # Warm-up yfinance en background (no en replay — el contexto lo carga el dashboard).
    if not replay_mode:
        asyncio.create_task(_warmup_yfinance(cfg, state.router, state.health), name='YFinanceWarmup')
    else:
        logger.info('Warm-up yfinance omitido — modo replay')

    # ETradeARSource — solo en Windows.
    # En modo replay (ws-mode de replay.py), la fuente DDE no debe arrancar —
    # los ticks vienen del CSV replay que se conecta externamente.
    replay_mode = os.environ.get('MDS_REPLAY_MODE') == '1'

    if cfg.etrade_ar.enabled and platform.system() == 'Windows' and not replay_mode:
        from src.sources.etrader_ar  import ETradeARSource
        from src.sources.dde_bridge import DDEBridgeConfig
        from src.sources.base       import TickSourceConfig

        bridge_cfg = DDEBridgeConfig(
            dde_server=     cfg.etrade_ar.dde_server,
            dde_topic=      cfg.etrade_ar.dde_topic,
            separator=      cfg.etrade_ar.separator,
            market=         cfg.etrade_ar.market,
            segment=        cfg.etrade_ar.segment,
            default_plazo=  cfg.etrade_ar.default_plazo,
            poll_interval_s=cfg.etrade_ar.poll_interval_s,
            stale_timeout_s=cfg.etrade_ar.stale_timeout_s,
            size_multiplier=getattr(cfg.etrade_ar, 'size_multiplier', 10.0),
            prefixes=       cfg.etrade_ar.prefixes,
        )

        # Plazos por simbolo desde symbols.yaml.
        plazos = {s.symbol: s.plazo for s in cfg.symbols}

        source_cfg = TickSourceConfig(
            source_id='etrade_ar',
            symbols=[s.symbol for s in cfg.symbols],
        )
        state.source = ETradeARSource(
            config=source_cfg,
            bridge_config=bridge_cfg,
            plazos=plazos,
        )
        state.health.register('etrade_ar')

        # Conectamos el tick al router y al health monitor.
        def on_tick(tick):
            state.health.on_tick('etrade_ar')
            state.metrics.tick_received('etrade_ar')
            state.router.route(tick)

        state.source.on_tick(on_tick)

        state.source_task = asyncio.create_task(
            _run_source_with_reconnect(
                state.source,
                state.health,
                state.metrics,
                max_retries=cfg.etrade_ar.max_retries,
                base_delay=cfg.etrade_ar.base_delay_s,
            ),
            name='ETradeARSource',
        )
        logger.info('ETradeARSource iniciada (%d simbolos)', len(cfg.symbols))

    elif cfg.etrade_ar.enabled and platform.system() != 'Windows':
        logger.warning(
            'ETradeARSource deshabilitada: requiere Windows (plataforma actual: %s)',
            platform.system(),
        )

    logger.info(
        'MDS listo en %s:%d  simbolos=%d',
        cfg.server.host, cfg.server.port, len(cfg.symbols),
    )

    app.state.mds = state
    app.state.cfg = cfg
    app.state.replay_mode = replay_mode
    yield

    # -- Shutdown --
    logger.info('MDS deteniendo...')

    # Detener fuente.
    if state.source:
        await state.source.disconnect()
    if state.source_task:
        state.source_task.cancel()
        try:
            await state.source_task
        except (asyncio.CancelledError, Exception):
            pass

    # Detener tareas de fondo.
    for task in (state.clock_task, state.stale_task):
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    # Flush final a disco.
    for writer in (state.tick_writer, state.bar_writer,
                   state.of_writer, state.fp_writer):
        if writer:
            writer.close_all()

    logger.info('MDS detenido.')


# -- App ----------------------------------------------------------------------

app = FastAPI(
    title='Market Data Service',
    version=MDS_CONTRACT_VERSION,
    lifespan=lifespan,
)

app.include_router(rest_router)

# Servir el dashboard en GET /
_DASHBOARD = Path(__file__).parent.parent / 'dashboard' / 'index.html'

@app.get('/', include_in_schema=False)
async def dashboard() -> FileResponse:
    return FileResponse(_DASHBOARD)


@app.websocket('/ws')
async def ws_endpoint(websocket: WebSocket) -> None:
    state = websocket.app.state.mds
    state.metrics.ws_client_connected()
    try:
        await state.ws_manager.handle_client(websocket)
    finally:
        state.metrics.ws_client_disconnected()


@app.get('/metrics')
async def metrics_endpoint() -> JSONResponse:
    return JSONResponse(app.state.mds.metrics.snapshot())


# ── Endpoints de control del replay (solo disponibles en modo replay) ─────────

@app.post('/replay/speed/{value}')
async def replay_speed(value: float) -> JSONResponse:
    """Cambia la velocidad del replay en tiempo real."""
    state = app.state.mds
    if not getattr(app.state, 'replay_mode', False):
        return JSONResponse({'error': 'No hay replay activo'}, status_code=400)
    if state.source is None:
        return JSONResponse({'error': 'Fuente no disponible'}, status_code=503)
    state.source.speed = max(0.1, value)
    return JSONResponse({'speed': state.source.speed})


@app.post('/replay/pause')
async def replay_pause() -> JSONResponse:
    """Pausa el replay."""
    state = app.state.mds
    if not getattr(app.state, 'replay_mode', False) or state.source is None:
        return JSONResponse({'error': 'No hay replay activo'}, status_code=400)
    state.source.pause()
    return JSONResponse({'paused': True})


@app.post('/replay/resume')
async def replay_resume() -> JSONResponse:
    """Reanuda el replay."""
    state = app.state.mds
    if not getattr(app.state, 'replay_mode', False) or state.source is None:
        return JSONResponse({'error': 'No hay replay activo'}, status_code=400)
    state.source.resume()
    return JSONResponse({'paused': False})


@app.get('/replay/status')
async def replay_status() -> JSONResponse:
    """Estado actual del replay."""
    state = app.state.mds
    if not getattr(app.state, 'replay_mode', False):
        return JSONResponse({'active': False})
    src = state.source
    if src is None:
        return JSONResponse({'active': False, 'speed': 0, 'paused': False})
    return JSONResponse({
        'active':  True,
        'speed':   getattr(src, 'speed', 0),
        'paused':  getattr(src, 'is_paused', False),
    })


@app.get('/config')
async def config_endpoint() -> JSONResponse:
    """Configuracion activa del servicio (sin credenciales)."""
    cfg         = app.state.cfg
    replay_mode = getattr(app.state, 'replay_mode', False)
    replay_date = os.environ.get('MDS_REPLAY_DATE', None)
    return JSONResponse({
        'server':      {'host': cfg.server.host, 'port': cfg.server.port},
        'symbols':     [s.symbol for s in cfg.symbols],
        'timeframes':  {s.symbol: s.timeframes for s in cfg.symbols},
        'plazos':      {s.symbol: s.plazo for s in cfg.symbols},
        'fill_gaps':   cfg.bar_builder.fill_gaps,
        'cache_size':  cfg.bar_builder.cache_size,
        'persistence': cfg.persistence.enabled,
        'replay_mode': replay_mode,
        'replay_date': replay_date,
        'sources': {
            'etrade_ar':  cfg.etrade_ar.enabled and not replay_mode,
            'yfinance':   cfg.yfinance.enabled,
            'csv_replay': replay_mode,
        },
    })


# -- Entry point --------------------------------------------------------------

def main() -> None:
    cfg = load_config()
    uvicorn.run(
        'src.api.main:app',
        host=cfg.server.host,
        port=cfg.server.port,
        reload=False,
        log_level=cfg.logging.level.lower(),
    )


if __name__ == '__main__':
    main()
    
	