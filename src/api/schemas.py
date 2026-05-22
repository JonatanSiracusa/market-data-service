"""
Schemas Pydantic v2 para el API del MDS.

Define los tipos de mensajes de control del cliente WebSocket
y los modelos de respuesta de los endpoints REST.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


# ── Mensajes de control: cliente → servidor ───────────────────────────────────

MsgType = Literal['bar', 'footprint', 'orderflow', 'book', 'tick', 'divergence']


class SubscribeMsg(BaseModel):
    """Suscripcion a un simbolo/timeframe/tipos de mensaje."""
    action:  Literal['subscribe']
    symbol:  str
    tf:      Optional[str]        = None   # None = solo book o tick (sin timeframe)
    types:   list[MsgType]        = Field(default_factory=lambda: ['bar'])

    @field_validator('symbol')
    @classmethod
    def symbol_upper(cls, v: str) -> str:
        return v.upper()

    @field_validator('types')
    @classmethod
    def types_not_empty(cls, v: list) -> list:
        if not v:
            raise ValueError('types no puede estar vacio')
        return v


class UnsubscribeMsg(BaseModel):
    """Cancelacion de suscripcion."""
    action: Literal['unsubscribe']
    symbol: str
    tf:     Optional[str]   = None
    types:  list[MsgType]   = Field(default_factory=lambda: ['bar'])

    @field_validator('symbol')
    @classmethod
    def symbol_upper(cls, v: str) -> str:
        return v.upper()


class ReplayMsg(BaseModel):
    """Solicitud de replay de las ultimas N barras del cache."""
    action: Literal['replay']
    symbol: str
    tf:     str
    n:      int = Field(default=100, ge=1, le=1000)

    @field_validator('symbol')
    @classmethod
    def symbol_upper(cls, v: str) -> str:
        return v.upper()


class PingMsg(BaseModel):
    action: Literal['ping']


# ── Mensajes de salida: servidor → cliente ────────────────────────────────────

class StatusMsg(BaseModel):
    """Mensaje de estado del protocolo."""
    v:      str
    type:   Literal['status']
    code:   str
    detail: Optional[str] = None


class ErrorMsg(BaseModel):
    """Mensaje de error del protocolo."""
    v:      str
    type:   Literal['error']
    code:   str
    detail: str


class PongMsg(BaseModel):
    v:    str
    type: Literal['pong']


# ── REST: respuestas ──────────────────────────────────────────────────────────

class BarResponse(BaseModel):
    """Barra OHLCV serializada para REST."""
    symbol:           str
    tf:               str
    ts:               str       # ISO 8601 UTC
    src:              str
    open:             float
    high:             float
    low:              float
    close:            float
    volume:           float
    buy_volume:       float
    sell_volume:      float
    delta:            float
    cumulative_delta: float
    delta_high:       float
    delta_low:        float
    tick_count:       int
    is_gap:           bool


class SourceStatusResponse(BaseModel):
    """Estado de una fuente de datos."""
    source_id:     str
    status:        str       # 'connected' | 'disconnected' | 'unknown'
    last_tick_at:  Optional[str] = None
    ticks_total:   int = 0
    errors_total:  int = 0


class HealthResponse(BaseModel):
    """Estado global del servicio."""
    status:        str       # 'ok' | 'degraded' | 'down'
    version:       str
    sources:       list[SourceStatusResponse]
    symbols_active: int
    uptime_secs:   float


class SymbolInfo(BaseModel):
    """Simbolo activo con sus timeframes."""
    symbol:     str
    timeframes: list[str]
    source:     str


class SubscriptionResponse(BaseModel):
    """Confirmacion de una suscripcion POST."""
    symbol:     str
    timeframes: list[str]
    created:    bool
    
	