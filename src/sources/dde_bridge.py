"""
Puente entre el servidor DDE de e-trader y el event loop asyncio del MDS.

pywin32 implementa DDE Request (polling sincrono) pero NO StartAdvise.
Por eso usamos polling: un hilo dedicado consulta todos los items
cada poll_interval_s segundos y emite un RawDDETick cuando el precio
o el volumen cambian respecto a la lectura anterior.

Flujo:
    Hilo DDE (polling)                Hilo asyncio (main)
    ──────────────────────────        ──────────────────────
    loop: conv.Request(item)          TickRouter.route()
          comparar con prev                ▲
          si cambio → emit                 │
          loop.call_soon_threadsafe() ─────┘
                asyncio.Queue
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import sys as _sys

logger = logging.getLogger(__name__)


# ── Tipos de datos internos ───────────────────────────────────────────────────

@dataclass(frozen=True)
class RawDDETick:
    """Tick crudo con todos los campos leidos en un ciclo de polling."""
    symbol:      str
    raw_fields:  dict[str, str]     # {'lst': '6415.0', 'bpr': '6415.0', ...}
    received_at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class DDEConnectionStatus:
    """Cambio en el estado de conexion de la fuente DDE."""
    connected: bool
    message:   str


# ── Configuracion ─────────────────────────────────────────────────────────────

@dataclass
class DDEBridgeConfig:
    """
    Parametros de conexion al servidor DDE de e-trader.
    Todos los valores confirmados por inspeccion directa.
    """
    dde_server:  str = 'veta_JavaDdeServer'   # confirmado
    dde_topic:   str = 'MyTopic'               # confirmado
    separator:   str = '_\xd6_'               # confirmado: _Ö_
    market:      str = 'MERV'                  # confirmado
    segment:     str = 'XMEV'                  # confirmado
    default_plazo: str = '24hs'

    # Prefijos confirmados por dde_l2_discover.py
    prefixes: dict[str, str] = field(default_factory=lambda: {
        'lst':  'lst?',    # ultimo precio operado
        'bpr':  'bpr?',    # precio bid nivel 1
        'bsi':  'bsi?',    # cantidad bid nivel 1
        'opr':  'opr?',    # precio ask nivel 1
        'osi':  'osi?',    # cantidad ask nivel 1
        'voln': 'voln?',   # monto nominal (volumen)
        'vole': 'vole?',   # monto en pesos
        'ltu':  'ltu?',    # hora de ultima operacion
    })

    # Segundos entre cada ciclo de polling.
    # 100ms da ~10 lecturas por segundo — reduce significativamente los ticks
    # perdidos entre operaciones sin sobrecargar el servidor DDE.
    poll_interval_s: float = 0.1

    # Segundos sin respuesta antes de reconectar.
    stale_timeout_s: float = 30.0

    # Factor de conversion del campo voln. El DDE puede reportar el monto
    # nominal en unidades distintas al valor real. Verificar comparando
    # un tick del tape del MDS con el T&S de e-trader.
    size_multiplier: float = 10.0


# ── Bridge ────────────────────────────────────────────────────────────────────

class DDEBridge:
    """
    Puente DDE → asyncio usando polling con Request.

    Lanza un hilo dedicado que:
    1. Conecta al veta_JavaDdeServer|MyTopic via pywin32.
    2. Cada poll_interval_s lee todos los campos de cada simbolo via Request.
    3. Si el precio o el volumen cambiaron, emite un RawDDETick a la Queue.
    4. En caso de error, espera y reconecta automaticamente.
    """

    def __init__(
        self,
        symbols:  list[str],
        loop:     asyncio.AbstractEventLoop,
        config:   Optional[DDEBridgeConfig] = None,
        plazos:   Optional[dict[str, str]] = None,
    ) -> None:
        self._symbols = [s.upper() for s in symbols]
        self._loop    = loop
        self._config  = config or DDEBridgeConfig()
        self._plazos  = plazos or {}

        self._queue: asyncio.Queue = asyncio.Queue(maxsize=0)

        self._thread:   Optional[threading.Thread] = None
        self._stop_evt: threading.Event             = threading.Event()
        self._running:  bool                        = False

        # Ultimo precio/volumen leido por simbolo (para detectar cambios).
        # {symbol: {'lst': '6415.0', 'voln': '185000', ...}}
        self._prev: dict[str, dict[str, str]] = {s: {} for s in self._symbols}

    # ── API publica ───────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._running:
            return
        self._running  = True
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._run_dde_thread,
            name='DDEBridge',
            daemon=True,
        )
        self._thread.start()
        logger.info('DDEBridge iniciado (%d simbolos)', len(self._symbols))

    def stop(self) -> None:
        self._running = False
        self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        logger.info('DDEBridge detenido')

    async def get_tick(self):
        return await self._queue.get()

    @property
    def is_running(self) -> bool:
        return self._running

    def item_for(self, prefix: str, symbol: str, plazo: str) -> str:
        sep = self._config.separator
        return (
            f'{prefix}'
            f'{self._config.market}{sep}'
            f'{self._config.segment}{sep}'
            f'{symbol}{sep}'
            f'{plazo}'
        )

    # ── Hilo DDE ──────────────────────────────────────────────────────────────

    def _run_dde_thread(self) -> None:
        if _sys.platform != 'win32':
            msg = 'DDEBridge solo funciona en Windows.'
            logger.critical(msg)
            self._publish_status(connected=False, message=msg)
            return

        try:
            import win32ui   # debe importarse antes que dde
            import dde as _dde
        except ImportError:
            msg = 'pywin32 no instalado: pip install pywin32'
            logger.critical(msg)
            self._publish_status(connected=False, message=msg)
            return

        logger.debug('Hilo DDE iniciado (tid=%d)', threading.get_ident())

        while self._running and not self._stop_evt.is_set():
            try:
                self._polling_session(_dde)
            except Exception as exc:
                logger.error('Error en sesion DDE: %s', exc, exc_info=True)
                self._publish_status(connected=False, message=str(exc))
                if self._running:
                    logger.info('Reintentando en 5s...')
                    self._stop_evt.wait(timeout=5.0)

        logger.debug('Hilo DDE terminado')

    def _polling_session(self, _dde) -> None:
        """Sesion de polling: conectar y leer en loop hasta error o stop."""
        server = _dde.CreateServer()
        server.Create('MDS_Poller')

        try:
            conv = _dde.CreateConversation(server)
            conv.ConnectTo(self._config.dde_server, self._config.dde_topic)
            logger.info('DDE conectado a %s|%s',
                        self._config.dde_server, self._config.dde_topic)
            self._publish_status(connected=True, message='Conectado')

            last_data_at = time.monotonic()

            while self._running and not self._stop_evt.is_set():
                got_data = self._poll_all(conv)

                if got_data:
                    last_data_at = time.monotonic()
                elif time.monotonic() - last_data_at > self._config.stale_timeout_s:
                    raise RuntimeError(
                        f'Sin datos por mas de {self._config.stale_timeout_s}s'
                    )

                self._stop_evt.wait(timeout=self._config.poll_interval_s)

        finally:
            try:
                server.Destroy()
            except Exception:
                pass

    def _poll_all(self, conv) -> bool:
        """
        Lee todos los campos de todos los simbolos via Request.
        Emite un RawDDETick por simbolo si el precio o volumen cambiaron.
        Retorna True si al menos un simbolo tuvo datos.
        """
        got_any = False

        for symbol in self._symbols:
            plazo  = self._plazos.get(symbol, self._config.default_plazo)
            fields: dict[str, str] = {}

            for field_key, prefix in self._config.prefixes.items():
                item = self.item_for(prefix, symbol, plazo)
                try:
                    raw = conv.Request(item)
                    if raw is not None:
                        val = str(raw).strip()
                        if val:
                            fields[field_key] = val
                except Exception as exc:
                    logger.debug('Request fallido %s: %s', item, exc)

            if not fields.get('lst') or not fields.get('voln'):
                continue

            got_any = True

            # Emitimos solo cuando ltu cambia — indica una nueva operacion real.
            # Si ltu no cambio, lst y voln pueden ser distintos por ruido del DDE
            # pero no hubo una transaccion nueva.
            # Fallback: si ltu no esta disponible, usamos precio o volumen.
            prev = self._prev.get(symbol, {})
            ltu_changed    = fields.get('ltu')  != prev.get('ltu')
            price_changed  = fields.get('lst')  != prev.get('lst')
            volume_changed = fields.get('voln') != prev.get('voln')

            # Emitir si ltu cambio (nueva operacion confirmada) o,
            # si ltu no esta disponible, si precio o volumen cambiaron.
            has_ltu   = bool(fields.get('ltu'))
            should_emit = (ltu_changed if has_ltu
                           else (price_changed or volume_changed))

            if should_emit:
                self._prev[symbol] = dict(fields)
                tick = RawDDETick(symbol=symbol, raw_fields=fields)
                self._loop.call_soon_threadsafe(
                    self._queue.put_nowait, tick
                )
                logger.debug(
                    'Tick emitido: %s  lst=%s  voln=%s  ltu=%s',
                    symbol, fields.get('lst'), fields.get('voln'),
                    fields.get('ltu'),
                )

        return got_any

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _publish_status(self, connected: bool, message: str) -> None:
        status = DDEConnectionStatus(connected=connected, message=message)
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, status)
        except Exception:
            pass
        
		