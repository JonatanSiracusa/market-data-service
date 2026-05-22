"""
Fuente de ticks desde e-trader Argentina via DDE.

Consume RawDDETick del DDEBridge, parsea los campos confirmados
y emite EnrichedTick al TickRouter.

Campos DDE confirmados (dde_l2_discover.py):
    lst?   ultimo precio operado  →  EnrichedTick.price
    bpr?   precio bid             →  EnrichedTick.bid_price
    bsi?   cantidad bid           →  EnrichedTick.bid_size
    opr?   precio ask             →  EnrichedTick.ask_price
    osi?   cantidad ask           →  EnrichedTick.ask_size
    voln?  monto nominal          →  EnrichedTick.size  (volumen nominal)
    vole?  monto en pesos         →  (metadata, no se usa en OHLCV)
    ltu?   hora ultima operacion  →  EnrichedTick.timestamp

Separador confirmado: _Ö_ (_\\xd6_)
Formato del item: prefijo?MERV_Ö_XMEV_Ö_SYMBOL_Ö_PLAZO
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, date, timezone, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from src.contracts import EnrichedTick
from src.sources.base import TickSource, TickSourceConfig
from src.sources.dde_bridge import DDEBridge, DDEBridgeConfig, RawDDETick, DDEConnectionStatus

logger = logging.getLogger(__name__)

# Zona horaria del MERV.
TZ_AR = ZoneInfo('America/Argentina/Buenos_Aires')


class ETradeARSource(TickSource):
    """
    Fuente de ticks en tiempo real desde e-trader Argentina via DDE.

    Conecta al veta_JavaDdeServer, suscribe los 8 campos confirmados
    para cada simbolo, parsea los valores y emite EnrichedTick.

    El aggressor_side se deja en 'unknown' — el AggressorClassifier
    del TickRouter lo asigna via Lee-Ready usando bid/ask del tick.

    Windows-only. En otros sistemas operativos connect() lanza
    NotImplementedError.
    """

    def __init__(
        self,
        config:       TickSourceConfig,
        bridge_config: Optional[DDEBridgeConfig] = None,
        plazos:        Optional[dict[str, str]] = None,
    ) -> None:
        """
        config:        simbolos a suscribir y source_id
        bridge_config: parametros DDE (servidor, topico, separador, etc.)
        plazos:        plazo por simbolo: {'AL30': 'CI', 'GGAL': '24hs'}
        """
        super().__init__(config)
        self._bridge_config = bridge_config or DDEBridgeConfig()
        self._plazos        = plazos or {}
        self._bridge:       Optional[DDEBridge] = None
        # Volumen nominal acumulado de la lectura anterior por simbolo.
        # Necesario para calcular el volumen incremental del tick.
        self._prev_voln: dict[str, float] = {}

    # ── Interfaz TickSource ───────────────────────────────────────────────────

    async def connect(self) -> None:
        """
        Inicia el DDEBridge y comienza a emitir ticks.
        Bloquea hasta que se llama disconnect().
        """
        import sys
        if sys.platform != 'win32':
            raise NotImplementedError(
                'ETradeARSource solo funciona en Windows.'
            )

        loop = asyncio.get_event_loop()
        self._bridge = DDEBridge(
            symbols=self.config.symbols,
            loop=loop,
            config=self._bridge_config,
            plazos=self._plazos,
        )

        # Registramos el callback de Advise antes de iniciar el hilo.
        self._bridge_config  # solo para tener la referencia

        self._running = True
        self._bridge.start()

        logger.info(
            'ETradeARSource conectando (%d simbolos)...',
            len(self.config.symbols),
        )

        try:
            await self._consume_loop()
        finally:
            self._running = False
            if self._bridge:
                self._bridge.stop()

    async def disconnect(self) -> None:
        self._running = False
        if self._bridge:
            self._bridge.stop()

    # ── Loop de consumo ───────────────────────────────────────────────────────

    async def _consume_loop(self) -> None:
        """
        Consume items de la Queue del DDEBridge y los procesa.
        Corre en el event loop asyncio.
        """
        while self._running:
            try:
                item = await asyncio.wait_for(
                    self._bridge.get_tick(),
                    timeout=1.0,
                )
            except asyncio.TimeoutError:
                continue
            except Exception as exc:
                logger.error('Error leyendo Queue DDE: %s', exc)
                continue

            if isinstance(item, DDEConnectionStatus):
                self._handle_status(item)
            elif isinstance(item, RawDDETick):
                tick = self._parse(item)
                if tick is not None:
                    self._emit(tick)

    def _handle_status(self, status: DDEConnectionStatus) -> None:
        if status.connected:
            logger.info('DDE conectado: %s', status.message)
        else:
            logger.warning('DDE desconectado: %s', status.message)

    # ── Parseo ────────────────────────────────────────────────────────────────

    def _parse(self, raw: RawDDETick) -> Optional[EnrichedTick]:
        """
        Convierte un RawDDETick a EnrichedTick.

        El campo 'voln' del DDE de e-trader retorna el volumen nominal
        ACUMULADO del dia, no el volumen de la transaccion individual.
        Calculamos la diferencia con la lectura anterior para obtener
        el volumen real del tick.

        Retorna None si los campos minimos no estan disponibles o si el
        volumen diferencial es <= 0 (lectura repetida sin nueva operacion).
        """
        fields = raw.raw_fields
        symbol = raw.symbol

        # Campos obligatorios.
        price    = _parse_float(fields.get('lst'))
        voln_acc = _parse_float(fields.get('voln'))   # acumulado del dia

        if price is None or price <= 0:
            logger.debug('Tick descartado: precio invalido (%s)', fields.get('lst'))
            return None
        if voln_acc is None or voln_acc < 0:
            logger.debug('Tick descartado: voln invalido (%s)', fields.get('voln'))
            return None

        # Calculamos el volumen diferencial (incremento desde la lectura anterior).
        prev_voln = self._prev_voln.get(symbol)

        if prev_voln is None:
            # Primera lectura del dia: establecemos el baseline sin emitir tick.
            # voln_acc acumula todo el volumen operado desde las 11:00.
            # Si arrancamos a las 14:00, prev_voln=0 generaria un tick enorme
            # con todo el volumen de la manana. En cambio, usamos el valor
            # actual como punto de partida y el proximo incremento sera real.
            logger.info('Baseline voln establecido para %s: %.0f', symbol, voln_acc)
            self._prev_voln[symbol] = voln_acc
            return None

        size = voln_acc - prev_voln

        if size <= 0:
            if voln_acc < prev_voln:
                # Rollover de sesion: el acumulado reinicio.
                logger.info('Rollover de voln para %s: %.0f → %.0f',
                            symbol, prev_voln, voln_acc)
                size = voln_acc
            else:
                logger.debug('Tick descartado: sin incremento de voln '
                             '(prev=%.0f, curr=%.0f)', prev_voln, voln_acc)
                self._prev_voln[symbol] = voln_acc
                return None

        self._prev_voln[symbol] = voln_acc
        if size is None or size < 0:
            logger.debug('Tick descartado: volumen invalido (%s)', fields.get('voln'))
            return None

        # Aplicamos el factor de conversion del campo voln.
        # El DDE puede reportar en unidades que difieren del nominal real.
        size *= self._bridge_config.size_multiplier

        # Timestamp: preferimos la hora del sistema (momento del poll) sobre
        # el campo ltu de e-trader, que tiene resolucion de segundos y puede
        # estar varios segundos desactualizado respecto al poll.
        # Solo usamos ltu para detectar cambios (fix B en dde_bridge.py).
        timestamp = datetime.now(tz=timezone.utc)

        # Campos opcionales del book.
        bid_price = _parse_float(fields.get('bpr'))
        bid_size  = _parse_float(fields.get('bsi'))
        ask_price = _parse_float(fields.get('opr'))
        ask_size  = _parse_float(fields.get('osi'))

        return EnrichedTick(
            symbol=raw.symbol,
            price=price,
            size=size,
            timestamp=timestamp,
            source=self.config.source_id,
            aggressor_side='unknown',        # Lee-Ready lo asigna despues
            aggressor_confidence='unknown',
            bid_price=bid_price,
            bid_size=bid_size,
            ask_price=ask_price,
            ask_size=ask_size,
        )

    def _parse_timestamp(self, ltu: str) -> datetime:
        """
        Parsea el campo 'ltu' (hora de ultima operacion) a datetime UTC.

        El DDE de e-trader entrega la hora en formato 'HH:MM:SS' o 'H:MM:SS'
        en hora local de Argentina (America/Argentina/Buenos_Aires).
        Combinamos con la fecha actual para construir el datetime completo.

        Si el campo esta vacio o es invalido, usamos la hora actual en UTC.
        """
        if not ltu:
            return datetime.now(tz=timezone.utc)

        try:
            # Formato confirmado: 'HH:MM:SS' o 'H:MM:SS' (ej: '16:59:5')
            parts = ltu.strip().split(':')
            if len(parts) == 3:
                hour, minute, second = int(parts[0]), int(parts[1]), int(parts[2])
                today_ar = date.today()
                dt_ar    = datetime(
                    today_ar.year, today_ar.month, today_ar.day,
                    hour, minute, second,
                    tzinfo=TZ_AR,
                )
                return dt_ar.astimezone(timezone.utc)
        except (ValueError, IndexError) as exc:
            logger.debug('No se pudo parsear ltu=%r: %s', ltu, exc)

        return datetime.now(tz=timezone.utc)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_float(val: Optional[str]) -> Optional[float]:
    """
    Parsea un string numerico del DDE.
    El DDE puede devolver strings con coma decimal o punto.
    Retorna None si el valor es None, vacio o no numerico.
    """
    if not val:
        return None
    try:
        # e-trader Argentina usa punto como separador decimal (confirmado).
        return float(val.strip())
    except ValueError:
        return None
    
	