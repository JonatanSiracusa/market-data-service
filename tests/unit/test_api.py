"""
Tests del API layer: ws_protocol, ws_manager y REST endpoints.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, AsyncMock

import pytest

from src.api.ws_protocol import (
    parse_control_message,
    make_status,
    make_error,
    make_pong,
)
from src.api.schemas import SubscribeMsg, UnsubscribeMsg, ReplayMsg, PingMsg
from src.api.ws_manager import WebSocketManager, SubKey
from src.contracts import OHLCVBar, FootprintBar, FootprintLevel, BookSnapshot, BookLevel


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_bar(symbol: str = 'GGAL', tf: str = '1m') -> OHLCVBar:
    return OHLCVBar(
        symbol=symbol, timeframe=tf,
        timestamp=datetime(2024, 1, 15, 14, 1, 0, tzinfo=timezone.utc),
        open=285.0, high=287.0, low=284.5, close=286.0,
        volume=500_000.0, buy_volume=300_000.0, sell_volume=200_000.0,
        delta=100_000.0, cumulative_delta=150_000.0,
        delta_high=120_000.0, delta_low=-10_000.0,
        tick_count=42, is_gap=False, source='etrade_ar',
    )


def _make_cache(bars: list[OHLCVBar] | None = None) -> MagicMock:
    cache = MagicMock()
    cache.last_n.return_value  = bars or []
    cache.latest.return_value  = bars[0] if bars else None
    return cache


# ── Tests de ws_protocol ──────────────────────────────────────────────────────

class TestParseControlMessage:

    def test_subscribe_valido(self):
        raw = '{"action": "subscribe", "symbol": "GGAL", "tf": "5m", "types": ["bar"]}'
        msg = parse_control_message(raw)
        assert isinstance(msg, SubscribeMsg)
        assert msg.symbol == 'GGAL'
        assert msg.tf     == '5m'
        assert msg.types  == ['bar']

    def test_subscribe_symbol_normalizado_a_mayusculas(self):
        raw = '{"action": "subscribe", "symbol": "ggal", "tf": "5m", "types": ["bar"]}'
        msg = parse_control_message(raw)
        assert isinstance(msg, SubscribeMsg)
        assert msg.symbol == 'GGAL'

    def test_subscribe_multiples_tipos(self):
        raw = '{"action": "subscribe", "symbol": "GGAL", "tf": "5m", "types": ["bar", "footprint", "orderflow"]}'
        msg = parse_control_message(raw)
        assert isinstance(msg, SubscribeMsg)
        assert set(msg.types) == {'bar', 'footprint', 'orderflow'}

    def test_subscribe_book_sin_tf(self):
        raw = '{"action": "subscribe", "symbol": "GGAL", "types": ["book"]}'
        msg = parse_control_message(raw)
        assert isinstance(msg, SubscribeMsg)
        assert msg.tf is None

    def test_unsubscribe_valido(self):
        raw = '{"action": "unsubscribe", "symbol": "GGAL", "tf": "5m", "types": ["bar"]}'
        msg = parse_control_message(raw)
        assert isinstance(msg, UnsubscribeMsg)

    def test_replay_valido(self):
        raw = '{"action": "replay", "symbol": "GGAL", "tf": "5m", "n": 100}'
        msg = parse_control_message(raw)
        assert isinstance(msg, ReplayMsg)
        assert msg.n == 100

    def test_replay_n_default(self):
        raw = '{"action": "replay", "symbol": "GGAL", "tf": "5m"}'
        msg = parse_control_message(raw)
        assert isinstance(msg, ReplayMsg)
        assert msg.n == 100

    def test_ping_valido(self):
        raw = '{"action": "ping"}'
        msg = parse_control_message(raw)
        assert isinstance(msg, PingMsg)

    def test_json_invalido_retorna_none(self):
        assert parse_control_message('no es json') is None

    def test_sin_action_retorna_none(self):
        assert parse_control_message('{"symbol": "GGAL"}') is None

    def test_action_desconocida_retorna_none(self):
        assert parse_control_message('{"action": "unknown"}') is None

    def test_subscribe_sin_symbol_retorna_none(self):
        assert parse_control_message('{"action": "subscribe"}') is None

    def test_replay_n_negativo_retorna_none(self):
        raw = '{"action": "replay", "symbol": "GGAL", "tf": "5m", "n": -1}'
        assert parse_control_message(raw) is None


class TestMakeMessages:

    def test_make_status(self):
        msg = json.loads(make_status('subscribed', 'GGAL 5m'))
        assert msg['type']   == 'status'
        assert msg['code']   == 'subscribed'
        assert msg['detail'] == 'GGAL 5m'
        assert 'v' in msg

    def test_make_error(self):
        msg = json.loads(make_error('unknown_symbol', 'XXXX'))
        assert msg['type']   == 'error'
        assert msg['code']   == 'unknown_symbol'
        assert msg['detail'] == 'XXXX'

    def test_make_pong(self):
        msg = json.loads(make_pong())
        assert msg['type'] == 'pong'

    def test_make_status_sin_detail(self):
        msg = json.loads(make_status('ok'))
        assert 'detail' not in msg


# ── Tests de WebSocketManager ─────────────────────────────────────────────────

class TestSubKey:

    def test_igualdad(self):
        k1 = SubKey(symbol='GGAL', tf='5m', type='bar')
        k2 = SubKey(symbol='GGAL', tf='5m', type='bar')
        assert k1 == k2

    def test_diferente_tipo(self):
        k1 = SubKey(symbol='GGAL', tf='5m', type='bar')
        k2 = SubKey(symbol='GGAL', tf='5m', type='footprint')
        assert k1 != k2

    def test_hashable(self):
        k = SubKey(symbol='GGAL', tf='5m', type='bar')
        s = {k}
        assert k in s


class TestWebSocketManagerPublish:
    """Tests del enrutamiento interno de mensajes (sin WebSocket real)."""

    def _make_manager(self, bars=None) -> WebSocketManager:
        cache = _make_cache(bars)
        return WebSocketManager(cache=cache, queue_size=10, initial_bars=5)

    def test_on_bar_publica_a_suscriptor(self):
        mgr    = self._make_manager()
        queue  = asyncio.Queue(maxsize=10)
        client = MagicMock()
        client.queue         = queue
        client.is_subscribed = lambda k: (
            k.symbol == 'GGAL' and k.type in ('bar', 'orderflow')
        )
        client.msgs_sent     = 0
        mgr._clients['test'] = client

        bar = _make_bar('GGAL', '1m')
        mgr.on_bar(bar)

        # Deben haber llegado 2 mensajes: 'bar' y 'orderflow'
        assert queue.qsize() == 2

    def test_on_bar_no_publica_a_no_suscriptor(self):
        mgr    = self._make_manager()
        queue  = asyncio.Queue(maxsize=10)
        client = MagicMock()
        client.queue         = queue
        client.is_subscribed = lambda k: False   # no suscripto a nada
        mgr._clients['test'] = client

        mgr.on_bar(_make_bar('GGAL', '1m'))
        assert queue.qsize() == 0

    def test_on_bar_drop_oldest_si_queue_llena(self):
        mgr    = self._make_manager()
        queue  = asyncio.Queue(maxsize=2)
        # Llenamos la queue.
        queue.put_nowait('old_1')
        queue.put_nowait('old_2')

        client = MagicMock()
        client.queue         = queue
        client.is_subscribed = lambda k: k.type == 'bar'
        mgr._clients['test'] = client

        bar = _make_bar('GGAL', '1m')
        mgr.on_bar(bar)

        # La queue sigue con 2 elementos pero 'old_1' fue descartado.
        assert queue.qsize() == 2
        item1 = queue.get_nowait()
        # El primer mensaje debe ser 'old_2' (old_1 fue dropped).
        assert item1 == 'old_2'

    def test_on_bar_publica_json_valido(self):
        mgr   = self._make_manager()
        queue = asyncio.Queue(maxsize=10)
        client = MagicMock()
        client.queue         = queue
        client.is_subscribed = lambda k: k.type == 'bar'
        mgr._clients['test'] = client

        mgr.on_bar(_make_bar())

        frame = queue.get_nowait()
        msg   = json.loads(frame)
        assert msg['type']   == 'bar'
        assert msg['symbol'] == 'GGAL'
        assert 'open' in msg
        assert 'delta' in msg
        assert 'v' in msg

    def test_on_book_publica_a_suscriptor_book(self):
        mgr   = self._make_manager()
        queue = asyncio.Queue(maxsize=10)
        client = MagicMock()
        client.queue         = queue
        client.is_subscribed = lambda k: k.type == 'book'
        mgr._clients['test'] = client

        snap = BookSnapshot(
            symbol='GGAL',
            timestamp=datetime(2024, 1, 15, 14, 0, tzinfo=timezone.utc),
            bids=(BookLevel(price=285.0, size=100),),
            asks=(BookLevel(price=286.0, size=50),),
        )
        mgr.on_book(snap)

        assert queue.qsize() == 1
        msg = json.loads(queue.get_nowait())
        assert msg['type']   == 'book'
        assert msg['symbol'] == 'GGAL'

    def test_client_count(self):
        mgr = self._make_manager()
        assert mgr.client_count == 0
        mgr._clients['a'] = MagicMock()
        mgr._clients['b'] = MagicMock()
        assert mgr.client_count == 2


# ── Tests de REST schemas ─────────────────────────────────────────────────────

class TestBarResponse:

    def test_bar_to_response(self):
        from src.api.rest_router import _bar_to_response
        bar  = _make_bar()
        resp = _bar_to_response(bar)
        assert resp.symbol == 'GGAL'
        assert resp.tf     == '1m'
        assert resp.open   == 285.0
        assert resp.delta  == 100_000.0
        assert resp.is_gap is False


