"""
Parseo de mensajes de control del cliente WebSocket.

El cliente envia JSON con un campo 'action' que discrimina el tipo.
Este modulo valida y convierte el JSON crudo a los schemas tipados.
"""

from __future__ import annotations

import json
import logging
from typing import Union

from pydantic import ValidationError

from src.api.schemas import (
    SubscribeMsg,
    UnsubscribeMsg,
    ReplayMsg,
    PingMsg,
)
from src.contracts import MDS_CONTRACT_VERSION

logger = logging.getLogger(__name__)

ControlMsg = Union[SubscribeMsg, UnsubscribeMsg, ReplayMsg, PingMsg]


def parse_control_message(raw: str) -> ControlMsg | None:
    """
    Parsea un mensaje de control recibido desde el cliente WebSocket.

    Retorna el mensaje tipado o None si el mensaje es invalido.
    Los errores de validacion se logean como warnings — no se propagan.

    Ejemplos de mensajes validos:
        {"action": "subscribe",   "symbol": "GGAL", "tf": "5m", "types": ["bar"]}
        {"action": "unsubscribe", "symbol": "GGAL", "tf": "5m", "types": ["bar"]}
        {"action": "replay",      "symbol": "GGAL", "tf": "5m", "n": 100}
        {"action": "ping"}
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning('Mensaje WebSocket no es JSON valido: %s — %s', raw[:100], exc)
        return None

    if not isinstance(data, dict):
        logger.warning('Mensaje WebSocket no es un objeto JSON: %r', data)
        return None

    action = data.get('action')
    if not action:
        logger.warning('Mensaje WebSocket sin campo "action": %r', data)
        return None

    try:
        if action == 'subscribe':
            return SubscribeMsg(**data)
        if action == 'unsubscribe':
            return UnsubscribeMsg(**data)
        if action == 'replay':
            return ReplayMsg(**data)
        if action == 'ping':
            return PingMsg(**data)
    except (ValidationError, TypeError) as exc:
        logger.warning('Mensaje WebSocket invalido (action=%r): %s', action, exc)
        return None

    logger.warning('Accion WebSocket desconocida: %r', action)
    return None


def make_status(code: str, detail: str | None = None) -> str:
    """Construye un mensaje de status serializado como JSON."""
    msg: dict = {
        'v':    MDS_CONTRACT_VERSION,
        'type': 'status',
        'code': code,
    }
    if detail is not None:
        msg['detail'] = detail
    return json.dumps(msg)


def make_error(code: str, detail: str) -> str:
    """Construye un mensaje de error serializado como JSON."""
    return json.dumps({
        'v':      MDS_CONTRACT_VERSION,
        'type':   'error',
        'code':   code,
        'detail': detail,
    })


def make_pong() -> str:
    return json.dumps({'v': MDS_CONTRACT_VERSION, 'type': 'pong'})

