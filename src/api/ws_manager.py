"""
Gestor de conexiones WebSocket del MDS.

Implementa el modelo de suscripcion del plan:
    - Una conexion por cliente, multiples suscripciones
    - Suscripcion por (symbol, tf, type)
    - Replay del cache al suscribirse
    - Queue por cliente con estrategia drop-oldest ante overflow

El WebSocketManager recibe callbacks del TickRouter cuando se cierra
una barra, un footprint o un snapshot del book, y los enruta a los
clientes que tienen la suscripcion correspondiente.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Optional, TYPE_CHECKING

from fastapi import WebSocket, WebSocketDisconnect

from src.contracts import OHLCVBar, FootprintBar, BookSnapshot, MDS_CONTRACT_VERSION
from src.api.ws_protocol import (
    parse_control_message,
    make_status,
    make_error,
    make_pong,
    SubscribeMsg,
    UnsubscribeMsg,
    ReplayMsg,
    PingMsg,
)

if TYPE_CHECKING:
    from src.core.bar_cache import BarCache

logger = logging.getLogger(__name__)


# ── Clave de suscripcion ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class SubKey:
    """
    Identifica una suscripcion unica.
    tf es None para tipos que no tienen timeframe (book, tick).
    """
    symbol: str
    tf:     Optional[str]
    type:   str                  # 'bar' | 'footprint' | 'orderflow' | 'book' | 'tick'


# ── Estado de un cliente ──────────────────────────────────────────────────────

@dataclass
class ClientState:
    ws:            WebSocket
    client_id:     str
    queue:         asyncio.Queue
    subscriptions: set[SubKey] = field(default_factory=set)
    connected_at:  float       = field(default_factory=time.monotonic)
    msgs_sent:     int         = 0

    def is_subscribed(self, key: SubKey) -> bool:
        return key in self.subscriptions

    def subscribe(self, key: SubKey) -> None:
        self.subscriptions.add(key)

    def unsubscribe(self, key: SubKey) -> None:
        self.subscriptions.discard(key)


# ── WebSocketManager ──────────────────────────────────────────────────────────

class WebSocketManager:
    """
    Gestiona el ciclo de vida de las conexiones WebSocket y el enrutamiento
    de mensajes a los clientes segun sus suscripciones.
    """

    def __init__(
        self,
        cache:        'BarCache',
        queue_size:   int = 500,
        initial_bars: int = 200,
    ) -> None:
        self._cache        = cache
        self._queue_size   = queue_size
        self._initial_bars = initial_bars

        # {client_id: ClientState}
        self._clients: dict[str, ClientState] = {}
        self._lock = asyncio.Lock()

        # Contador para IDs unicos.
        self._next_id = 0

    # ── Entrada de conexiones ─────────────────────────────────────────────────

    async def handle_client(self, ws: WebSocket) -> None:
        """
        Handler principal por conexion WebSocket.
        Se llama desde el endpoint de FastAPI y bloquea
        hasta que el cliente se desconecta.
        """
        await ws.accept()
        client_id = self._next_client_id()
        client    = ClientState(
            ws=ws,
            client_id=client_id,
            queue=asyncio.Queue(maxsize=self._queue_size),
        )

        async with self._lock:
            self._clients[client_id] = client

        logger.info('WS cliente conectado: %s (total: %d)',
                    client_id, len(self._clients))

        try:
            await asyncio.gather(
                self._recv_loop(client),
                self._send_loop(client),
            )
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.warning('Error en cliente WS %s: %s', client_id, exc)
        finally:
            async with self._lock:
                self._clients.pop(client_id, None)
            logger.info('WS cliente desconectado: %s (total: %d)',
                        client_id, len(self._clients))

    # ── Loops de recepcion y envio ────────────────────────────────────────────

    async def _recv_loop(self, client: ClientState) -> None:
        """Recibe mensajes de control del cliente y los procesa."""
        async for raw in client.ws.iter_text():
            msg = parse_control_message(raw)
            if msg is None:
                await self._enqueue(
                    client,
                    make_error('invalid_message', f'Mensaje invalido: {raw[:80]}'),
                )
                continue

            if isinstance(msg, PingMsg):
                await self._enqueue(client, make_pong())

            elif isinstance(msg, SubscribeMsg):
                await self._handle_subscribe(client, msg)

            elif isinstance(msg, UnsubscribeMsg):
                await self._handle_unsubscribe(client, msg)

            elif isinstance(msg, ReplayMsg):
                await self._handle_replay(client, msg)

    async def _send_loop(self, client: ClientState) -> None:
        """Consume la queue del cliente y envia los mensajes."""
        while True:
            frame = await client.queue.get()
            try:
                await client.ws.send_text(frame)
                client.msgs_sent += 1
            except Exception as exc:
                logger.debug('Error enviando a cliente %s: %s',
                             client.client_id, exc)
                break

    # ── Handlers de mensajes de control ──────────────────────────────────────

    async def _handle_subscribe(
        self, client: ClientState, msg: SubscribeMsg,
    ) -> None:
        """Procesa una suscripcion nueva."""
        for msg_type in msg.types:
            key = SubKey(symbol=msg.symbol, tf=msg.tf, type=msg_type)
            client.subscribe(key)

            # Para 'bar' y 'footprint' enviamos el historial del cache.
            if msg_type == 'bar' and msg.tf:
                await self._send_replay(client, msg.symbol, msg.tf)

        await self._enqueue(
            client,
            make_status(
                'subscribed',
                f'{msg.symbol} {msg.tf or ""} {msg.types}',
            ),
        )
        logger.debug('Cliente %s suscripto: %s %s %s',
                     client.client_id, msg.symbol, msg.tf, msg.types)

    async def _handle_unsubscribe(
        self, client: ClientState, msg: UnsubscribeMsg,
    ) -> None:
        """Procesa una cancelacion de suscripcion."""
        for msg_type in msg.types:
            key = SubKey(symbol=msg.symbol, tf=msg.tf, type=msg_type)
            client.unsubscribe(key)

        await self._enqueue(
            client,
            make_status('unsubscribed', f'{msg.symbol} {msg.tf or ""}'),
        )

    async def _handle_replay(
        self, client: ClientState, msg: ReplayMsg,
    ) -> None:
        """Envia las ultimas N barras del cache al cliente."""
        await self._enqueue(
            client,
            make_status('replay_start', f'{msg.symbol} {msg.tf} n={msg.n}'),
        )
        sent = await self._send_replay(client, msg.symbol, msg.tf, n=msg.n)
        await self._enqueue(
            client,
            make_status('replay_end', f'sent={sent}'),
        )

    # ── Envio del cache historico ─────────────────────────────────────────────

    async def _send_replay(
        self,
        client: ClientState,
        symbol: str,
        tf:     str,
        n:      int | None = None,
    ) -> int:
        """Envia las ultimas N barras del cache como mensajes historicos."""
        n_bars = n or self._initial_bars
        bars   = self._cache.last_n(symbol, tf, n_bars)
        for bar in bars:
            msg = bar.to_ws_message()
            msg['type'] = 'historical'
            await self._enqueue(client, json.dumps(msg))
        return len(bars)

    # ── Callbacks del TickRouter ──────────────────────────────────────────────

    def on_tick(self, tick) -> None:
        """Recibe un tick clasificado del TickRouter y lo publica."""
        frame = json.dumps({
            'v':          MDS_CONTRACT_VERSION,
            'type':       'tick',
            'symbol':     tick.symbol,
            'ts':         tick.timestamp.isoformat(),
            'price':      tick.price,
            'size':       tick.size,
            'side':       tick.aggressor_side,
            'confidence': tick.aggressor_confidence,
            'bid':        tick.bid_price,
            'ask':        tick.ask_price,
        })
        self._publish(SubKey(symbol=tick.symbol, tf=None, type='tick'), frame)

    def on_divergence(self, div) -> None:
        """Recibe una divergencia del DivergenceRegistry y la publica."""
        d = div.to_dict()
        # Renombramos 'type' a 'div_type' para no colisionar con el campo
        # 'type' del protocolo WS que indica el tipo de mensaje.
        d['div_type'] = d.pop('type')
        frame = json.dumps({
            'v':    MDS_CONTRACT_VERSION,
            'type': 'divergence',
            **d,
        })
        self._publish(
            SubKey(symbol=div.symbol, tf=div.timeframe, type='divergence'),
            frame,
        )

    def on_bar(self, bar: OHLCVBar) -> None:
        """Recibe una barra cerrada del TickRouter y la publica."""
        frame = json.dumps(bar.to_ws_message())
        self._publish(SubKey(symbol=bar.symbol, tf=bar.timeframe, type='bar'),
                      frame)

        # Tambien publicamos el orderflow como mensaje separado.
        of_frame = json.dumps({
            'v':                '1',
            'type':             'orderflow',
            'symbol':           bar.symbol,
            'tf':               bar.timeframe,
            'ts':               bar.timestamp.isoformat(),
            'delta':            bar.delta,
            'cumulative_delta': bar.cumulative_delta,
            'delta_high':       bar.delta_high,
            'delta_low':        bar.delta_low,
            'buy_volume':       bar.buy_volume,
            'sell_volume':      bar.sell_volume,
            'buy_pct':          round(bar.buy_volume / bar.volume * 100, 1)
                                if bar.volume > 0 else 0.0,
            'sell_pct':         round(bar.sell_volume / bar.volume * 100, 1)
                                if bar.volume > 0 else 0.0,
        })
        self._publish(
            SubKey(symbol=bar.symbol, tf=bar.timeframe, type='orderflow'),
            of_frame,
        )

    def on_footprint(self, fb: FootprintBar) -> None:
        """Recibe un footprint del TickRouter y lo publica."""
        frame = json.dumps(fb.to_ws_message())
        self._publish(
            SubKey(symbol=fb.symbol, tf=fb.timeframe, type='footprint'),
            frame,
        )

    def on_book(self, snap: BookSnapshot) -> None:
        """Recibe un snapshot del book del TickRouter y lo publica."""
        frame = json.dumps(snap.to_ws_message())
        self._publish(SubKey(symbol=snap.symbol, tf=None, type='book'), frame)

    # ── Enrutamiento interno ──────────────────────────────────────────────────

    def _publish(self, key: SubKey, frame: str) -> None:
        """
        Publica un frame a todos los clientes suscritos a la key dada.
        Si la queue de un cliente esta llena, descarta el mensaje mas
        antiguo (drop-oldest) antes de insertar el nuevo.
        """
        for client in list(self._clients.values()):
            if not client.is_subscribed(key):
                continue
            if client.queue.full():
                try:
                    client.queue.get_nowait()   # descartamos el mas antiguo
                except asyncio.QueueEmpty:
                    pass
            try:
                client.queue.put_nowait(frame)
            except asyncio.QueueFull:
                pass   # ya descartamos arriba, esto no deberia pasar

    async def _enqueue(self, client: ClientState, frame: str) -> None:
        """Inserta un frame en la queue del cliente. Es coroutine para control de flujo."""
        if client.queue.full():
            try:
                client.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            client.queue.put_nowait(frame)
        except asyncio.QueueFull:
            pass

    # ── Info ──────────────────────────────────────────────────────────────────

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def _next_client_id(self) -> str:
        self._next_id += 1
        return f'ws_{self._next_id:04d}'
		