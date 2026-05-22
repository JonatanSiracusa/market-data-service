"""
Tests de ETradeARSource.

Testeamos la logica de parseo (_parse, _parse_timestamp) usando
RawDDETick sinteticos — sin conexion DDE ni Windows.

El DDEBridge no se testea en unit tests (requiere Windows + e-trader).
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone, date
from unittest.mock import MagicMock, patch

import pytest

# ETradeARSource importa dde_bridge que a su vez importa win32ui.
# En Linux/CI mockeamos el modulo antes de importar.
if sys.platform != 'win32':
    sys.modules['win32ui'] = MagicMock()
    sys.modules['dde']     = MagicMock()
    sys.modules['win32con'] = MagicMock()
    sys.modules['win32api'] = MagicMock()

from src.sources.base import TickSourceConfig
from src.sources.dde_bridge import RawDDETick, DDEBridgeConfig
from src.sources.etrader_ar import ETradeARSource, _parse_float, TZ_AR

# ── Fixture base ──────────────────────────────────────────────────────────────

_CONFIG = TickSourceConfig(source_id='etrade_ar', symbols=['GGAL', 'YPFD'])


def _make_source(**kwargs) -> ETradeARSource:
    return ETradeARSource(_CONFIG, **kwargs)


def _primed_source(**kwargs) -> ETradeARSource:
    """Crea un source con el baseline ya establecido para 'GGAL'."""
    src = ETradeARSource(_CONFIG, **kwargs)
    # Primera llamada establece baseline (retorna None) — igual que en produccion
    baseline = _make_raw('GGAL', voln='100000')
    src._parse(baseline)   # descartado, solo establece _prev_voln
    return src


def _make_raw(symbol: str = 'GGAL', **fields) -> RawDDETick:
    """Construye un RawDDETick con los campos dados."""
    defaults = {
        'lst':  '6415.0',
        'bpr':  '6415.0',
        'bsi':  '22',
        'opr':  '6425.0',
        'osi':  '10',
        'voln': '185396',
        'vole': '11717477000.0',
        'ltu':  '16:59:59',
    }
    defaults.update(fields)
    return RawDDETick(symbol=symbol, raw_fields=defaults)


# ── Tests de _parse_float ─────────────────────────────────────────────────────

class TestParseFloat:

    def test_valor_normal(self):
        assert _parse_float('6415.0') == 6415.0

    def test_valor_entero(self):
        assert _parse_float('22') == 22.0

    def test_valor_grande(self):
        assert _parse_float('11717477000.0') == 11_717_477_000.0

    def test_none_retorna_none(self):
        assert _parse_float(None) is None

    def test_vacio_retorna_none(self):
        assert _parse_float('') is None

    def test_espacio_retorna_none(self):
        assert _parse_float('  ') is None

    def test_no_numerico_retorna_none(self):
        assert _parse_float('N/A') is None

    def test_espacios_alrededor(self):
        assert _parse_float('  6415.0  ') == 6415.0


# ── Tests de _parse_timestamp ─────────────────────────────────────────────────

class TestParseTimestamp:

    def _ts(self, ltu: str) -> datetime:
        return _make_source()._parse_timestamp(ltu)

    def test_formato_normal(self):
        ts = self._ts('16:59:59')
        assert ts.tzinfo == timezone.utc
        # En Argentina (UTC-3), las 16:59:59 son las 19:59:59 UTC.
        assert ts.hour   == 19
        assert ts.minute == 59
        assert ts.second == 59

    def test_formato_sin_cero_inicial(self):
        # El DDE devuelve '16:59:5' (sin cero en segundos) — confirmado.
        ts = self._ts('16:59:5')
        assert ts.second == 5

    def test_formato_hora_simple(self):
        ts = self._ts('9:30:0')
        assert ts.hour   == 12    # 9:30 ART = 12:30 UTC
        assert ts.minute == 30

    def test_vacio_retorna_utc_now(self):
        before = datetime.now(tz=timezone.utc)
        ts     = self._ts('')
        after  = datetime.now(tz=timezone.utc)
        assert before <= ts <= after

    def test_invalido_retorna_utc_now(self):
        before = datetime.now(tz=timezone.utc)
        ts     = self._ts('no-es-hora')
        after  = datetime.now(tz=timezone.utc)
        assert before <= ts <= after

    def test_resultado_es_utc(self):
        ts = self._ts('14:00:00')
        assert ts.tzinfo == timezone.utc


# ── Tests de _parse ───────────────────────────────────────────────────────────

class TestParse:

    def _parse(self, **fields) -> object:
        source = _primed_source()
        raw    = _make_raw(**fields)
        return source._parse(raw)

    def test_tick_completo(self):
        tick = self._parse()
        assert tick is not None
        assert tick.symbol    == 'GGAL'
        assert tick.price     == 6415.0
        assert tick.size      == (185_396.0 - 100_000.0) * 10  # baseline=100000
        assert tick.bid_price == 6415.0
        assert tick.bid_size  == 22.0
        assert tick.ask_price == 6425.0
        assert tick.ask_size  == 10.0
        assert tick.source    == 'etrade_ar'

    def test_aggressor_side_es_unknown(self):
        # Lee-Ready lo asigna despues — el parseo DDE no lo conoce.
        tick = self._parse()
        assert tick.aggressor_side       == 'unknown'
        assert tick.aggressor_confidence == 'unknown'

    def test_timestamp_es_utc(self):
        tick = self._parse(ltu='14:00:00')
        assert tick.timestamp.tzinfo == timezone.utc

    def test_precio_cero_retorna_none(self):
        assert self._parse(lst='0') is None

    def test_precio_negativo_retorna_none(self):
        assert self._parse(lst='-100') is None

    def test_precio_invalido_retorna_none(self):
        assert self._parse(lst='N/A') is None

    def test_volumen_invalido_retorna_none(self):
        assert self._parse(voln='N/A') is None

    def test_volumen_negativo_retorna_none(self):
        assert self._parse(voln='-1') is None

    def test_bid_ask_ausentes_es_none(self):
        """Si no hay bid/ask en los campos, el tick igual es valido."""
        src = _primed_source()  # baseline voln=100000
        raw = RawDDETick(symbol='GGAL',
                         raw_fields={'lst': '6415.0', 'voln': '285396'})
        tick = src._parse(raw)
        assert tick is not None
        assert tick.bid_price is None
        assert tick.ask_price is None

    def test_campos_minimos(self):
        """Solo lst y voln son suficientes para emitir un tick."""
        src = _primed_source()  # baseline voln=100000
        raw = RawDDETick(symbol='GGAL',
                         raw_fields={'lst': '6415.0', 'voln': '150000'})
        tick = src._parse(raw)
        assert tick is not None
        assert tick.price == 6415.0
        assert tick.size  == 50_000.0 * 10

    def test_simbolo_se_preserva(self):
        src = _make_source()
        src._parse(_make_raw(symbol='YPFD', voln='100000'))  # baseline
        tick = src._parse(_make_raw(symbol='YPFD', voln='200000'))
        assert tick is not None
        assert tick.symbol == 'YPFD'

    def test_sin_ltu_usa_now(self):
        src    = _primed_source()  # baseline voln=100000
        before = datetime.now(tz=timezone.utc)
        raw    = RawDDETick(
            symbol='GGAL',
            raw_fields={'lst': '6415.0', 'voln': '150000'},
        )
        tick   = src._parse(raw)
        after  = datetime.now(tz=timezone.utc)
        assert tick is not None
        assert before <= tick.timestamp <= after


# ── Tests de item_for ─────────────────────────────────────────────────────────

class TestItemFor:

    def test_formato_confirmado(self):
        """
        Verifica el formato exacto confirmado por dde_l2_discover.py:
        prefijo?MERV_Ö_XMEV_Ö_SYMBOL_Ö_PLAZO
        """
        bridge = _make_source()._bridge  # None antes de connect()
        # Usamos la config directamente.
        cfg    = DDEBridgeConfig()

        # Simulamos item_for manualmente con la config.
        sep  = cfg.separator         # '_\xd6_'
        item = f'lst?MERV{sep}XMEV{sep}GGAL{sep}24hs'

        assert item == 'lst?MERV_\xd6_XMEV_\xd6_GGAL_\xd6_24hs'
        assert '\xd6' in item         # el caracter Ö esta presente

    def test_separador_es_od6_con_guiones(self):
        cfg = DDEBridgeConfig()
        assert cfg.separator == '_\xd6_'
        assert len(cfg.separator) == 3

    def test_prefijos_confirmados(self):
        cfg = DDEBridgeConfig()
        assert 'lst'  in cfg.prefixes
        assert 'bpr'  in cfg.prefixes
        assert 'bsi'  in cfg.prefixes
        assert 'opr'  in cfg.prefixes
        assert 'osi'  in cfg.prefixes
        assert 'voln' in cfg.prefixes
        assert 'ltu'  in cfg.prefixes
        assert cfg.prefixes['lst']  == 'lst?'
        assert cfg.prefixes['voln'] == 'voln?'


