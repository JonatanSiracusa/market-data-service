"""
Herramienta de replay: reproduce un dia completo de ticks desde CSV
a traves del pipeline completo del MDS.

Modos de operacion:

  MODO ESTANDAR (default)
      Corre el pipeline internamente, sin servidor.
      Rapido, sin dependencias de red.
      python scripts/replay.py --date 2024-01-15

  MODO WEBSOCKET (--ws-mode)
      Arranca el servidor MDS completo (FastAPI + WebSocket) en el mismo
      proceso y alimenta el TickRouter con los ticks del CSV.
      Los consumidores se conectan a ws://localhost:8001/ws igual que
      en produccion y reciben las barras a la velocidad configurada.
      Ideal para paper money / simulacion de ruedas pasadas.
      python scripts/replay.py --date 2024-01-15 --ws-mode --speed 5

Flags disponibles:
    --date        YYYY-MM-DD     Fecha a reproducir (requerido)
    --symbols     GGAL YPFD      Simbolos (default: todos los de symbols.yaml)
    --timeframes  1m 5m 30m      Timeframes (default: los de symbols.yaml)
    --speed       N              0=instantaneo, 1=tiempo real, 5=5x, 10=10x
    --save-bars                  Guarda barras en data/bars/
    --save-ticks                 Guarda ticks en data/ticks/
    --show-bars                  Imprime cada barra en consola
    --show-footprint             Imprime el footprint por nivel de precio
    --ws-mode                    Arranca el servidor WebSocket (paper money)
    --ws-port     8001           Puerto del servidor WebSocket
    --keep-alive                 En modo WS, mantiene el servidor despues del replay
    --data-dir    data/          Directorio de datos
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from src.config import load_config, SymbolConfig
from src.contracts import OHLCVBar, FootprintBar, EnrichedTick
from src.core.bar_cache   import BarCache
from src.core.bar_clock   import BarClock
from src.core.tick_router import TickRouter
from src.persistence.file_manager       import FileManager
from src.persistence.tick_writer        import TickWriterManager
from src.persistence.bar_writer         import BarWriterManager
from src.persistence.orderflow_writer   import OrderFlowWriterManager
from src.persistence.footprint_writer   import FootprintWriterManager
from src.sources.base       import TickSourceConfig
from src.sources.csv_replay import CSVReplaySource

logger = logging.getLogger(__name__)


# ── Args ──────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description='MDS Replay — reproduce un dia de ticks desde CSV',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument('--date',         required=True,
                   help='Fecha a reproducir. Formato: YYYY-MM-DD')
    p.add_argument('--symbols',      nargs='+', default=None,
                   help='Simbolos. Default: todos los de symbols.yaml')
    p.add_argument('--timeframes',   nargs='+', default=None,
                   help='Timeframes. Default: los de symbols.yaml')
    p.add_argument('--speed',        type=float, default=0.0,
                   help='Velocidad: 0=instantaneo  1=tiempo real  5=5x  10=10x')
    p.add_argument('--save-bars',    action='store_true',
                   help='Guarda barras en data/bars/')
    p.add_argument('--save-ticks',   action='store_true',
                   help='Guarda ticks en data/ticks/')
    p.add_argument('--save-footprint', action='store_true',
                   help='Guarda footprint en data/footprint/ (requerido para volume_profile.py)')
    p.add_argument('--overwrite',    action='store_true',
                   help='Elimina los CSV existentes antes de escribir (evita acumulacion entre corridas)')
    p.add_argument('--show-bars',    action='store_true',
                   help='Imprime cada barra en consola')
    p.add_argument('--show-footprint', action='store_true',
                   help='Imprime footprint por nivel de precio')
    p.add_argument('--ws-mode',      action='store_true',
                   help='Arranca servidor WebSocket (paper money / simulacion)')
    p.add_argument('--ws-port',      type=int, default=8001,
                   help='Puerto del servidor WebSocket')
    p.add_argument('--keep-alive',   action='store_true',
                   help='En modo WS, mantiene el servidor despues del replay')
    p.add_argument('--data-dir',     default=None,
                   help='Directorio de datos. Default: el de system.yaml')
    p.add_argument('--log-level',    default='WARNING',
                   choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
                   help='Nivel de logging del servidor (solo en --ws-mode)')
    return p.parse_args()


# ── Stats ─────────────────────────────────────────────────────────────────────

class ReplayStats:
    def __init__(self):
        self.ticks_processed = 0
        self.bars_generated: dict[str, int] = {}
        self.gaps_generated: dict[str, int] = {}
        self.start_time = time.monotonic()

    def on_bar(self, bar: OHLCVBar) -> None:
        key = f'{bar.symbol}/{bar.timeframe}'
        if bar.is_gap:
            self.gaps_generated[key] = self.gaps_generated.get(key, 0) + 1
        else:
            self.bars_generated[key] = self.bars_generated.get(key, 0) + 1

    def elapsed(self) -> float:
        return time.monotonic() - self.start_time

    def print_summary(self) -> None:
        elapsed = self.elapsed()
        print(f'\n{"=" * 60}')
        print('  RESUMEN DEL REPLAY')
        print(f'{"=" * 60}')
        print(f'  Ticks procesados : {self.ticks_processed}')
        print(f'  Tiempo total     : {elapsed:.2f}s')
        if elapsed > 0:
            print(f'  Ticks / segundo  : {self.ticks_processed / elapsed:.0f}')
        print()
        print(f'  {"Clave":20s}  {"Barras":>8s}  {"Gaps":>8s}')
        print(f'  {"-"*40}')
        all_keys = sorted(
            set(list(self.bars_generated) + list(self.gaps_generated))
        )
        for key in all_keys:
            bars = self.bars_generated.get(key, 0)
            gaps = self.gaps_generated.get(key, 0)
            print(f'  {key:20s}  {bars:>8d}  {gaps:>8d}')


# ── Impresion en consola ───────────────────────────────────────────────────────

def make_bar_printer(show_footprint: bool):
    last_fp: dict[str, FootprintBar] = {}

    def on_footprint(fb: FootprintBar) -> None:
        last_fp[f'{fb.symbol}/{fb.timeframe}'] = fb

    def on_bar(bar: OHLCVBar) -> None:
        if bar.is_gap:
            return
        buy_pct = sell_pct = 0.0
        if bar.volume > 0:
            buy_pct  = bar.buy_volume  / bar.volume * 100
            sell_pct = bar.sell_volume / bar.volume * 100
        print(
            f'[{bar.symbol} {bar.timeframe}] '
            f'{bar.timestamp.strftime("%H:%M:%S")}  '
            f'O={bar.open:.2f} H={bar.high:.2f} '
            f'L={bar.low:.2f} C={bar.close:.2f}  '
            f'vol={bar.volume:.0f}  ticks={bar.tick_count}  '
            f'buy={buy_pct:.0f}%  sell={sell_pct:.0f}%  '
            f'delta={bar.delta:+.0f}  cum={bar.cumulative_delta:+.0f}'
        )
        if show_footprint:
            key = f'{bar.symbol}/{bar.timeframe}'
            fp  = last_fp.get(key)
            if fp and fp.levels:
                for lvl in fp.levels:
                    print(
                        f'  {lvl.price:8.2f}  '
                        f'B={lvl.buy_volume:>8.0f}  '
                        f'S={lvl.sell_volume:>8.0f}  '
                        f'd={lvl.delta:+.0f}'
                    )

    return on_bar, on_footprint


# ── Helpers de configuracion de simbolos ──────────────────────────────────────

def resolve_sym_configs(args, cfg) -> list[SymbolConfig]:
    """Devuelve la lista de SymbolConfig segun los flags."""
    sym_configs = list(cfg.symbols)

    if args.symbols:
        requested = [s.upper() for s in args.symbols]
        sym_configs = [s for s in sym_configs if s.symbol in requested]
        # Simbolos no encontrados en el YAML: creamos configs minimos.
        found = {s.symbol for s in sym_configs}
        for sym in requested:
            if sym not in found:
                sym_configs.append(SymbolConfig(
                    symbol=sym, plazo='24hs', tick_size=0.01,
                    timeframes=args.timeframes or ['1m', '5m', '30m'],
                ))

    if args.timeframes:
        for sc in sym_configs:
            sc.timeframes = list(args.timeframes)

    return sym_configs


# ── Replay de un simbolo ──────────────────────────────────────────────────────

async def replay_symbol(
    sc:          SymbolConfig,
    csv_path:    Path,
    speed:       float,
    router:      TickRouter,
    stats:       ReplayStats,
    tick_writer: TickWriterManager | None,
) -> None:
    if not csv_path.exists():
        print(f'  [--] {sc.symbol}: CSV no encontrado en {csv_path}')
        return

    cfg    = TickSourceConfig(source_id='csv', symbols=[sc.symbol])
    source = CSVReplaySource(cfg, path=csv_path, speed=speed)

    def on_tick(tick: EnrichedTick) -> None:
        stats.ticks_processed += 1
        if tick_writer:
            tick_writer.write(tick)
        router.route(tick)

    source.on_tick(on_tick)
    print(f'  Reproduciendo {sc.symbol} '
          f'({csv_path.name}, speed={speed}x)...')
    await source.connect()


# ── Fin del replay: cerrar barras y limpiar ───────────────────────────────────

async def finish_replay(
    router:      TickRouter,
    clock:       BarClock,
    clock_task:  asyncio.Task,
    replay_date: date,
    stats:       ReplayStats,
    cache:       BarCache,
    sym_configs: list[SymbolConfig],
    bar_writer:  BarWriterManager | None,
    of_writer:   OrderFlowWriterManager | None,
    tick_writer: TickWriterManager | None,
    fp_writer:   FootprintWriterManager | None = None,
) -> None:
    # Heartbeat final para cerrar la ultima barra activa.
    close_ts = datetime.combine(
        replay_date, datetime.strptime('20:00', '%H:%M').time(),
    ).replace(tzinfo=timezone.utc)
    router.heartbeat_all(close_ts)
    await asyncio.sleep(0.1)

    clock.stop()
    clock_task.cancel()
    try:
        await clock_task
    except asyncio.CancelledError:
        pass

    if tick_writer:
        tick_writer.close_all()
        print(f'  Ticks guardados     : {tick_writer.total_rows}')
    if bar_writer:
        bar_writer.close_all()
        print(f'  Barras guardadas    : {bar_writer.total_rows}')
    if of_writer:
        of_writer.close_all()
        print(f'  OrderFlow guardado  : {of_writer.total_rows}')
    if fp_writer:
        fp_writer.close_all()
        print(f'  Footprint guardado  : {fp_writer.total_rows} niveles')

    stats.print_summary()

    # Cache final.
    print(f'\n{"=" * 60}')
    print('  CACHE FINAL (ultimas 3 barras reales por clave)')
    print(f'{"=" * 60}')
    for sc in sym_configs:
        for tf in sc.timeframes:
            bars = [b for b in cache.last_n(sc.symbol, tf, 5) if not b.is_gap]
            if bars:
                last = bars[-1]
                print(
                    f'  {sc.symbol}/{tf:5s}  '
                    f'{last.timestamp.strftime("%H:%M:%S")}  '
                    f'C={last.close:.2f}  '
                    f'delta={last.delta:+.0f}  '
                    f'cum={last.cumulative_delta:+.0f}'
                )
    print()


# ── Helper: overwrite ─────────────────────────────────────────────────────────

def _delete_existing_csvs(
    fm:           FileManager,
    sym_configs:  list,
    replay_date,
    save_ticks:   bool,
    save_bars:    bool,
    save_footprint: bool,
) -> None:
    """Elimina los CSV de salida existentes antes de escribir."""
    deleted = 0
    for sc in sym_configs:
        if save_ticks:
            p = fm.tick_path(sc.symbol, replay_date)
            if p.exists():
                p.unlink()
                deleted += 1
        if save_bars:
            for tf in sc.timeframes:
                for path_fn in (fm.bar_path, fm.orderflow_path):
                    p = path_fn(sc.symbol, tf, replay_date)
                    if p.exists():
                        p.unlink()
                        deleted += 1
        if save_footprint:
            for tf in sc.timeframes:
                p = fm.footprint_path(sc.symbol, tf, replay_date)
                if p.exists():
                    p.unlink()
                    deleted += 1
    if deleted:
        print(f'  [overwrite] {deleted} archivos eliminados.')


# ── MODO ESTANDAR ─────────────────────────────────────────────────────────────

async def run_standard(args, cfg, sym_configs, fm, replay_date) -> None:
    """Modo sin servidor: pipeline interno, maximo rendimiento."""
    cache  = BarCache(max_bars=cfg.bar_builder.cache_size)
    clock  = BarClock(interval_secs=cfg.bar_clock.interval_secs)
    router = TickRouter(bar_cache=cache, bar_clock=clock, fill_gaps=True)
    stats  = ReplayStats()

    for sc in sym_configs:
        router.subscribe_symbol(sc.symbol, sc.timeframes, tick_size=sc.tick_size)

    router.on_bar(stats.on_bar)

    if args.show_bars or args.show_footprint:
        bar_cb, fp_cb = make_bar_printer(args.show_footprint)
        router.on_bar(bar_cb)
        router.on_footprint(fp_cb)

    tick_writer = bar_writer = of_writer = fp_writer = None

    # Si --overwrite, eliminamos los CSV existentes antes de escribir.
    if getattr(args, 'overwrite', False):
        _delete_existing_csvs(fm, sym_configs, replay_date,
                              args.save_ticks, args.save_bars, args.save_footprint)

    if args.save_ticks:
        bar_writer = BarWriterManager(fm)
        of_writer  = OrderFlowWriterManager(fm)
        router.on_bar(bar_writer.write)
        router.on_bar(of_writer.write)
        print(f'  Barras se guardaran en: {fm._base / "bars"}')

    if args.save_footprint:
        fp_writer = FootprintWriterManager(fm)
        router.on_footprint(fp_writer.write)
        print(f'  Footprint se guardara en: {fm._base / "footprint"}')

    clock_task = asyncio.create_task(clock.run(), name='BarClock')

    for sc in sym_configs:
        await replay_symbol(
            sc=sc,
            csv_path=fm.tick_path(sc.symbol, replay_date),
            speed=args.speed,
            router=router,
            stats=stats,
            tick_writer=tick_writer,
        )

    await finish_replay(
        router=router, clock=clock, clock_task=clock_task,
        replay_date=replay_date, stats=stats, cache=cache,
        sym_configs=sym_configs, bar_writer=bar_writer,
        of_writer=of_writer, tick_writer=tick_writer,
        fp_writer=fp_writer,
    )


# ── MODO WEBSOCKET (paper money) ──────────────────────────────────────────────

async def run_ws_mode(args, cfg, sym_configs, fm, replay_date) -> None:
    """
    Modo servidor WebSocket: arranca el MDS completo y alimenta el
    TickRouter con ticks del CSV a la velocidad configurada.

    Los consumidores se conectan a ws://localhost:{port}/ws igual que
    en produccion y reciben las barras en tiempo real (segun speed).
    """
    import uvicorn
    from src.api.main import app, lifespan

    # Configuramos el puerto via env antes de que el lifespan lo lea.
    import os
    os.environ['MDS_PORT']      = str(args.ws_port)
    os.environ['MDS_LOG_LEVEL'] = args.log_level
    os.environ['MDS_REPLAY_MODE'] = '1'          # inhibe el arranque de DDE
    os.environ['MDS_REPLAY_DATE'] = args.date     # fecha del replay para el dashboard

    # Creamos el servidor uvicorn pero sin arrancarlo todavia.
    uv_config = uvicorn.Config(
        app=app,
        host='0.0.0.0',
        port=args.ws_port,
        log_level=args.log_level.lower(),
        loop='none',          # usamos el loop de asyncio del proceso actual
    )
    server = uvicorn.Server(uv_config)

    print(f'\n  Servidor WebSocket arrancando en ws://localhost:{args.ws_port}/ws')
    print(f'  Los consumidores pueden conectarse ahora.')
    print(f'  El replay arrancara en 2 segundos...\n')

    # Arrancamos el servidor en una tarea paralela.
    server_task = asyncio.create_task(server.serve(), name='UvicornServer')

    # Esperamos a que el servidor este listo.
    await asyncio.sleep(2.0)

    # Accedemos al TickRouter de la app que ya esta corriendo.
    mds_state = app.state.mds

    # Registramos simbolos adicionales si no estan en el YAML.
    for sc in sym_configs:
        mds_state.router.subscribe_symbol(
            sc.symbol, sc.timeframes, tick_size=sc.tick_size,
        )

    # Creamos las fuentes de replay ANTES de empezar para que el servidor
    # pueda controlar velocidad y pausa via /replay/speed, /replay/pause.
    replay_sources = []
    for sc in sym_configs:
        csv_path = fm.tick_path(sc.symbol, replay_date)
        if csv_path.exists():
            from src.sources.csv_replay import CSVReplaySource
            src = CSVReplaySource(
                TickSourceConfig(source_id='csv', symbols=[sc.symbol]),
                path=csv_path,
                speed=args.speed,
            )
            replay_sources.append((sc, src))

    # Registramos la primera fuente en mds_state para que /replay/* la controle.
    if replay_sources:
        mds_state.source = replay_sources[0][1]

    # Conectamos los callbacks de consola e impresion.
    stats = ReplayStats()
    mds_state.router.on_bar(stats.on_bar)

    if args.show_bars or args.show_footprint:
        bar_cb, fp_cb = make_bar_printer(args.show_footprint)
        mds_state.router.on_bar(bar_cb)
        mds_state.router.on_footprint(fp_cb)

    tick_writer = bar_writer = of_writer = fp_writer = None

    if args.save_ticks:
        tick_writer = TickWriterManager(fm)

    if args.save_bars:
        bar_writer = BarWriterManager(fm)
        of_writer  = OrderFlowWriterManager(fm)
        mds_state.router.on_bar(bar_writer.write)
        mds_state.router.on_bar(of_writer.write)

    if args.save_footprint:
        fp_writer = FootprintWriterManager(fm)
        mds_state.router.on_footprint(fp_writer.write)

    # Corremos el replay.
    print(f'  Iniciando replay de {replay_date} a {args.speed}x...')
    print(f'  Speed: {"instantaneo" if args.speed == 0 else f"{args.speed}x velocidad real"}')
    if args.speed > 0:
        print(f'  Ctrl+C para detener el replay en cualquier momento.\n')
    else:
        print()

    for sc, src in replay_sources:
        def _make_on_tick(sc_=sc):
            def on_tick(tick):
                stats.ticks_processed += 1
                if tick_writer:
                    tick_writer.write(tick)
                mds_state.router.route(tick)
            return on_tick
        src.on_tick(_make_on_tick())
        print(f'  Reproduciendo {sc.symbol} '
              f'({fm.tick_path(sc.symbol, replay_date).name}, speed={args.speed}x)...')
        await src.connect()

    # Heartbeat final.
    close_ts = datetime.combine(
        replay_date, datetime.strptime('20:00', '%H:%M').time(),
    ).replace(tzinfo=timezone.utc)
    mds_state.router.heartbeat_all(close_ts)
    await asyncio.sleep(0.5)

    if tick_writer:
        tick_writer.close_all()
        print(f'  Ticks guardados     : {tick_writer.total_rows}')
    if bar_writer:
        bar_writer.close_all()
        print(f'  Barras guardadas    : {bar_writer.total_rows}')
    if of_writer:
        of_writer.close_all()
    if fp_writer:
        fp_writer.close_all()
        print(f'  Footprint guardado  : {fp_writer.total_rows} niveles')

    stats.print_summary()

    if args.keep_alive:
        print(f'\n  Replay terminado. Servidor activo en :8001')
        print(f'  Las barras del replay estan en el cache.')
        print(f'  Ctrl+C para detener.\n')
        try:
            await server_task
        except asyncio.CancelledError:
            pass
    else:
        print(f'\n  Replay terminado. Deteniendo servidor...')
        server.should_exit = True
        await asyncio.sleep(0.5)
        server_task.cancel()
        try:
            await server_task
        except (asyncio.CancelledError, Exception):
            pass


# ── Entry point ───────────────────────────────────────────────────────────────

async def main() -> None:
    args = parse_args()

    try:
        replay_date = date.fromisoformat(args.date)
    except ValueError:
        print(f'ERROR: fecha invalida: {args.date!r}. Usar YYYY-MM-DD')
        sys.exit(1)

    cfg      = load_config()
    data_dir = Path(args.data_dir) if args.data_dir else cfg.persistence.base_path
    fm       = FileManager(data_dir)

    sym_configs = resolve_sym_configs(args, cfg)

    speed_label = (
        'instantaneo (0x)' if args.speed == 0
        else f'{args.speed}x velocidad real'
    )

    print(f'\n{"=" * 60}')
    print(f'  MDS Replay{"  [modo WebSocket]" if args.ws_mode else ""}')
    print(f'  Fecha    : {replay_date}')
    print(f'  Data dir : {data_dir}')
    print(f'  Simbolos : {[s.symbol for s in sym_configs]}')
    print(f'  Speed    : {speed_label}')
    if args.ws_mode:
        print(f'  WS port  : {args.ws_port}')
        print(f'  Keep alive: {args.keep_alive}')
    print(f'{"=" * 60}')

    if args.ws_mode:
        await run_ws_mode(args, cfg, sym_configs, fm, replay_date)
    else:
        await run_standard(args, cfg, sym_configs, fm, replay_date)


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print('\n  Replay interrumpido por el usuario.')
