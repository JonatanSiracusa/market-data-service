"""
Carga y valida la configuracion del MDS desde los archivos YAML.

Jerarquia de configuracion (orden de precedencia, mayor a menor):
    1. Variables de entorno  (MDS_PORT, MDS_LOG_LEVEL, etc.)
    2. Archivos YAML         (config/sources.yaml, symbols.yaml, system.yaml)
    3. Defaults del codigo

Las variables de entorno siempre ganan — permiten sobreescribir
cualquier valor del YAML sin editar archivos.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Directorio raiz del proyecto (donde esta este archivo y /config/).
_PROJECT_ROOT = Path(__file__).parent.parent


# ── Helpers de carga ──────────────────────────────────────────────────────────

def _load_yaml(path: Path) -> dict:
    """Carga un archivo YAML. Retorna dict vacio si no existe."""
    if not path.exists():
        logger.warning('Archivo de config no encontrado: %s', path)
        return {}
    try:
        import yaml
        with open(path, encoding='utf-8') as f:
            return yaml.safe_load(f) or {}
    except Exception as exc:
        logger.error('Error leyendo %s: %s', path, exc)
        return {}


def _env(key: str, fallback: str) -> str:
    """Lee una variable de entorno, con fallback al valor dado."""
    return os.environ.get(key, fallback)


def _env_float(key: str, fallback: float) -> float:
    try:
        return float(os.environ[key])
    except (KeyError, ValueError):
        return fallback


def _env_int(key: str, fallback: int) -> int:
    try:
        return int(os.environ[key])
    except (KeyError, ValueError):
        return fallback


def _env_bool(key: str, fallback: bool) -> bool:
    val = os.environ.get(key)
    if val is None:
        return fallback
    return val.lower() in ('true', '1', 'yes')


# ── Dataclasses de configuracion ──────────────────────────────────────────────

@dataclass
class ServerConfig:
    host:          str
    port:          int
    ws_queue_size: int
    initial_bars:  int


@dataclass
class BarBuilderConfig:
    cache_size:  int
    fill_gaps:   bool


@dataclass
class BarClockConfig:
    interval_secs: float


@dataclass
class PersistenceConfig:
    enabled:     bool
    base_path:   Path
    tick_flush_n: int
    tick_flush_s: float
    bar_flush_n:  int
    bar_flush_s:  float
    write_book:   bool


@dataclass
class MonitoringConfig:
    stale_secs:       float
    stale_check_secs: float


@dataclass
class LoggingConfig:
    level:  str
    format: str


@dataclass
class MarketConfig:
    timezone:       str
    open_time:      str
    close_time:     str
    fill_gaps:      bool
    extended_hours: bool


@dataclass
class SymbolConfig:
    symbol:     str
    plazo:      str
    tick_size:  float
    timeframes: list[str]


@dataclass
class ETradeARConfig:
    enabled:         bool
    dde_server:      str
    dde_topic:       str
    separator:       str
    market:          str
    segment:         str
    default_plazo:   str
    poll_interval_s: float
    stale_timeout_s: float
    prefixes:        dict[str, str]
    max_retries:     int
    base_delay_s:    float


@dataclass
class YFinanceConfig:
    enabled:          bool
    symbol_suffix:    str
    warm_up_bars:     int
    request_delay_s:  float


@dataclass
class CSVReplayConfig:
    enabled: bool
    path:    str
    speed:   float
    loop:    bool


@dataclass
class MDSConfig:
    """Configuracion completa del MDS."""
    server:      ServerConfig
    bar_builder: BarBuilderConfig
    bar_clock:   BarClockConfig
    persistence: PersistenceConfig
    monitoring:  MonitoringConfig
    logging:     LoggingConfig
    market:      MarketConfig
    symbols:     list[SymbolConfig]
    etrade_ar:   ETradeARConfig
    yfinance:    YFinanceConfig
    csv_replay:  CSVReplayConfig


# ── Funcion principal de carga ────────────────────────────────────────────────

def load_config(config_dir: Path | None = None) -> MDSConfig:
    """
    Carga la configuracion completa del MDS.

    Orden de precedencia:
        1. Variables de entorno
        2. Archivos YAML en config_dir
        3. Defaults

    config_dir: directorio donde estan sources.yaml, symbols.yaml, system.yaml.
                Default: <project_root>/config/
    """
    cfg_dir = config_dir or (_PROJECT_ROOT / 'config')

    sys_cfg  = _load_yaml(cfg_dir / 'system.yaml')
    sym_cfg  = _load_yaml(cfg_dir / 'symbols.yaml')
    src_cfg  = _load_yaml(cfg_dir / 'sources.yaml')

    # Extraemos subsecciones con defaults seguros.
    sys_srv  = sys_cfg.get('server', {})
    sys_bb   = sys_cfg.get('bar_builder', {})
    sys_clk  = sys_cfg.get('bar_clock', {})
    sys_per  = sys_cfg.get('persistence', {})
    sys_mon  = sys_cfg.get('monitoring', {})
    sys_log  = sys_cfg.get('logging', {})
    mkt      = sym_cfg.get('market', {})
    sources  = src_cfg.get('sources', {})
    eta_src  = sources.get('etrade_ar', {})
    yf_src   = sources.get('yfinance', {})
    csv_src  = sources.get('csv_replay', {})

    return MDSConfig(

        server=ServerConfig(
            host=          _env('MDS_HOST',        sys_srv.get('host', '0.0.0.0')),
            port=          _env_int('MDS_PORT',     sys_srv.get('port', 8001)),
            ws_queue_size= _env_int('MDS_WS_QUEUE', sys_srv.get('ws_queue_size', 500)),
            initial_bars=  _env_int('MDS_INITIAL_BARS', sys_srv.get('initial_bars', 200)),
        ),

        bar_builder=BarBuilderConfig(
            cache_size= _env_int('MDS_CACHE_SIZE', sys_bb.get('cache_size', 1000)),
            fill_gaps=  _env_bool('MDS_FILL_GAPS', sys_bb.get('fill_gaps', True)),
        ),

        bar_clock=BarClockConfig(
            interval_secs=_env_float('MDS_CLOCK_INTERVAL',
                                     sys_clk.get('interval_secs', 0.5)),
        ),

        persistence=PersistenceConfig(
            enabled=     sys_per.get('enabled', True),
            base_path=   Path(sys_per.get('base_path', 'data/')),
            tick_flush_n=sys_per.get('tick_flush_n', 100),
            tick_flush_s=sys_per.get('tick_flush_s', 5.0),
            bar_flush_n= sys_per.get('bar_flush_n', 50),
            bar_flush_s= sys_per.get('bar_flush_s', 10.0),
            write_book=  sys_per.get('write_book', False),
        ),

        monitoring=MonitoringConfig(
            stale_secs=      _env_float('MDS_STALE_SECS',
                                        sys_mon.get('stale_secs', 60.0)),
            stale_check_secs=sys_mon.get('stale_check_secs', 10.0),
        ),

        logging=LoggingConfig(
            level= _env('MDS_LOG_LEVEL', sys_log.get('level', 'INFO')),
            format=sys_log.get(
                'format',
                '%(asctime)s  %(levelname)-8s  %(name)s  %(message)s',
            ),
        ),

        market=MarketConfig(
            timezone=      mkt.get('timezone', 'America/Argentina/Buenos_Aires'),
            open_time=     mkt.get('open_time', '11:00'),
            close_time=    mkt.get('close_time', '17:00'),
            fill_gaps=     mkt.get('fill_gaps', True),
            extended_hours=mkt.get('extended_hours', False),
        ),

        symbols=[
            SymbolConfig(
                symbol=    s['symbol'].upper(),
                plazo=     s.get('plazo', '24hs'),
                tick_size= float(s.get('tick_size', 0.01)),
                timeframes=s.get('timeframes', ['1m', '5m', '30m']),
            )
            for s in sym_cfg.get('symbols', [])
        ],

        etrade_ar=ETradeARConfig(
            enabled=        eta_src.get('enabled', True),
            dde_server=     eta_src.get('dde_server', 'veta_JavaDdeServer'),
            dde_topic=      eta_src.get('dde_topic', 'MyTopic'),
            separator=      eta_src.get('separator', '_\xd6_'),
            market=         eta_src.get('market', 'MERV'),
            segment=        eta_src.get('segment', 'XMEV'),
            default_plazo=  eta_src.get('default_plazo', '24hs'),
            poll_interval_s=float(eta_src.get('poll_interval_s', 0.5)),
            stale_timeout_s=float(eta_src.get('stale_timeout_s', 30.0)),
            prefixes=       eta_src.get('prefixes', {
                'lst': 'lst?', 'bpr': 'bpr?', 'bsi': 'bsi?',
                'opr': 'opr?', 'osi': 'osi?', 'voln': 'voln?',
                'vole': 'vole?', 'ltu': 'ltu?',
            }),
            max_retries=    eta_src.get('reconnect', {}).get('max_retries', 20),
            base_delay_s=   eta_src.get('reconnect', {}).get('base_delay_s', 5.0),
        ),

        yfinance=YFinanceConfig(
            enabled=         yf_src.get('enabled', True),
            symbol_suffix=   yf_src.get('symbol_suffix', '.BA'),
            warm_up_bars=    int(yf_src.get('warm_up_bars', 200)),
            request_delay_s= float(yf_src.get('request_delay_s', 1.0)),
        ),

        csv_replay=CSVReplayConfig(
            enabled=csv_src.get('enabled', False),
            path=   csv_src.get('path', 'data/replay/'),
            speed=  float(csv_src.get('speed', 0.0)),
            loop=   bool(csv_src.get('loop', False)),
        ),
    )

