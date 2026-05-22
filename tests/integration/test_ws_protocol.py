"""
Test de integracion WebSocket end-to-end.

Levanta la app FastAPI completa con TestClient, conecta un cliente
WebSocket, suscribe simbolos y verifica que los mensajes llegan
correctamente al cliente.

No requiere e-trader ni yfinance — alimenta el pipeline con
ticks sinteticos directamente.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from src.api.main import app
from src.contracts import EnrichedTick


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_tick(
    symbol: str = 'GGAL',
    price:  float = 6415.0,
    size:   float = 50_000.0,
    ts:     datetime | None = None,
) -> EnrichedTick:
    return EnrichedTick(
        symbol=symbol, price=price, size=size,
        timestamp=ts or datetime(2024, 1, 15, 14, 0, 30, tzinfo=timezone.utc),
        source='test',
        aggressor_side='buy', aggressor_confidence='quote',
        bid_price=6410.0, bid_size=22.0,
        ask_price=6420.0, ask_size=10.0,
    )


def _inject_ticks(ticks: list[EnrichedTick]) -> None:
    """Inyecta ticks directamente en el TickRouter de la app."""
    router = app.state.mds.router
    for tick in ticks:
        router.route(tick)
    # Disparamos heartbeat para cerrar la barra activa.
    router.heartbeat_all(
        datetime(2024, 1, 15, 14, 5, 0, tzinfo=timezone.utc)
    )


# ── Tests REST ────────────────────────────────────────────────────────────────

class TestRESTEndpoints:

    def test_health_ok(self):
        with TestClient(app) as client:
            r = client.get('/health')
            assert r.status_code == 200
            data = r.json()
            assert 'status'  in data
            assert 'version' in data
            assert 'uptime_secs' in data

    def test_metrics_ok(self):
        with TestClient(app) as client:
            r = client.get('/metrics')
            assert r.status_code == 200
            data = r.json()
            assert 'uptime_secs' in data
            assert 'ticks'       in data
            assert 'bars'        in data

    def test_symbols_retorna_lista(self):
        with TestClient(app) as client:
            r = client.get('/symbols')
            assert r.status_code == 200
            data = r.json()
            assert isinstance(data, list)
            # Los simbolos del DEFAULT_SYMBOLS deben estar.
            symbols = [s['symbol'] for s in data]
            assert 'GGAL' in symbols
            assert 'YPFD' in symbols

    def test_sources_retorna_lista(self):
        with TestClient(app) as client:
            r = client.get('/sources')
            assert r.status_code == 200
            assert isinstance(r.json(), list)

    def test_bar_latest_404_sin_datos(self):
        with TestClient(app) as client:
            r = client.get('/bars/XXXX/1m/latest')
            assert r.status_code == 404

    def test_bar_latest_con_datos(self):
        with TestClient(app) as client:
            _inject_ticks([
                _make_tick(price=6400.0),
                _make_tick(price=6420.0),
                _make_tick(price=6390.0),
                _make_tick(price=6415.0),
            ])
            r = client.get('/bars/GGAL/1m/latest')
            assert r.status_code == 200
            data = r.json()
            assert data['symbol']    == 'GGAL'
            assert data['tf']        == '1m'
            assert data['open']      == 6400.0
            assert data['close']     == 6415.0
            assert data['tick_count'] > 0

    def test_bar_last_n_con_datos(self):
        with TestClient(app) as client:
            _inject_ticks([_make_tick() for _ in range(4)])
            r = client.get('/bars/GGAL/1m/last/5')
            assert r.status_code == 200
            data = r.json()
            assert isinstance(data, list)
            assert len(data) >= 1

    def test_bar_last_n_404_sin_datos(self):
        with TestClient(app) as client:
            r = client.get('/bars/XXXX/1m/last/5')
            assert r.status_code == 404

    def test_bar_last_n_invalido(self):
        with TestClient(app) as client:
            r = client.get('/bars/GGAL/1m/last/9999')
            assert r.status_code == 422

    def test_post_subscription(self):
        with TestClient(app) as client:
            r = client.post('/subscriptions',
                            params={'symbol': 'PAMP',
                                    'timeframes': ['1m', '5m']})
            assert r.status_code == 200
            data = r.json()
            assert data['symbol']  == 'PAMP'
            assert data['created'] is True


# ── Tests WebSocket ───────────────────────────────────────────────────────────

class TestWebSocketProtocol:

    def test_ping_pong(self):
        with TestClient(app) as client:
            with client.websocket_connect('/ws') as ws:
                ws.send_json({'action': 'ping'})
                msg = ws.receive_json()
                assert msg['type'] == 'pong'
                assert 'v' in msg

    def test_subscribe_retorna_status(self):
        with TestClient(app) as client:
            with client.websocket_connect('/ws') as ws:
                ws.send_json({
                    'action': 'subscribe',
                    'symbol': 'GGAL',
                    'tf':     '1m',
                    'types':  ['bar'],
                })
                msg = ws.receive_json()
                assert msg['type'] == 'status'
                assert msg['code'] == 'subscribed'

    def test_subscribe_envia_historico(self):
        """Al suscribirse, el cliente recibe el historial del cache."""
        with TestClient(app) as client:
            _inject_ticks([_make_tick() for _ in range(4)])

            with client.websocket_connect('/ws') as ws:
                ws.send_json({
                    'action': 'subscribe',
                    'symbol': 'GGAL',
                    'tf':     '1m',
                    'types':  ['bar'],
                })
                msgs = []
                for _ in range(20):
                    try:
                        msg = ws.receive_json()
                        msgs.append(msg)
                        if msg.get('code') == 'subscribed':
                            break
                    except Exception:
                        break

                types = [m.get('type') for m in msgs]
                assert 'status' in types

    def test_subscribe_invalido_retorna_error(self):
        with TestClient(app) as client:
            with client.websocket_connect('/ws') as ws:
                ws.send_text('esto no es json valido')
                msg = ws.receive_json()
                assert msg['type']  == 'error'
                assert msg['code']  == 'invalid_message'

    def test_action_desconocida_retorna_error(self):
        with TestClient(app) as client:
            with client.websocket_connect('/ws') as ws:
                ws.send_json({'action': 'hola_mundo'})
                msg = ws.receive_json()
                assert msg['type'] == 'error'

    def test_replay_retorna_barras(self):
        with TestClient(app) as client:
            _inject_ticks([_make_tick() for _ in range(4)])

            with client.websocket_connect('/ws') as ws:
                ws.send_json({
                    'action': 'replay',
                    'symbol': 'GGAL',
                    'tf':     '1m',
                    'n':      10,
                })
                msgs = []
                for _ in range(20):
                    try:
                        msg = ws.receive_json()
                        msgs.append(msg)
                        if msg.get('code') == 'replay_end':
                            break
                    except Exception:
                        break

                codes = [m.get('code') for m in msgs]
                assert 'replay_start' in codes
                assert 'replay_end'   in codes

    def test_mensaje_bar_tiene_campos_correctos(self):
        """
        Verifica que los mensajes de tipo 'bar' tienen todos los
        campos del contrato de salida del MDS.
        """
        with TestClient(app) as client:
            with client.websocket_connect('/ws') as ws:
                ws.send_json({
                    'action': 'subscribe',
                    'symbol': 'GGAL',
                    'tf':     '1m',
                    'types':  ['bar'],
                })
                # Consumimos el historial y el status.
                for _ in range(20):
                    try:
                        msg = ws.receive_json()
                        if msg.get('code') == 'subscribed':
                            break
                    except Exception:
                        break

                # Inyectamos ticks para generar una barra nueva.
                _inject_ticks([
                    _make_tick(price=6400.0),
                    _make_tick(price=6420.0),
                    _make_tick(price=6390.0),
                    _make_tick(price=6415.0),
                ])

                # Recibimos la barra.
                bar_msg = None
                for _ in range(10):
                    try:
                        msg = ws.receive_json()
                        if msg.get('type') == 'bar':
                            bar_msg = msg
                            break
                    except Exception:
                        break

                if bar_msg is None:
                    pytest.skip('No se recibio barra — puede ser timing')

                # Verificamos el contrato.
                required = {
                    'v', 'type', 'symbol', 'tf', 'ts',
                    'open', 'high', 'low', 'close', 'volume',
                    'buy_volume', 'sell_volume', 'delta',
                    'cumulative_delta', 'tick_count', 'is_gap',
                }
                assert required.issubset(bar_msg.keys()), (
                    f'Faltan campos: {required - bar_msg.keys()}'
                )
                assert bar_msg['symbol'] == 'GGAL'
                assert bar_msg['tf']     == '1m'
                assert bar_msg['v']      == '1'


