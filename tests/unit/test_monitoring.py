"""
Tests de monitoring: HealthMonitor y MDSMetrics.
"""

from __future__ import annotations

import time

import pytest

from src.monitoring.health  import HealthMonitor, SourceHealth
from src.monitoring.metrics import MDSMetrics, RateCounter


# ── Tests HealthMonitor ───────────────────────────────────────────────────────

class TestSourceHealth:

    def test_estado_inicial(self):
        h = SourceHealth(source_id='etrade_ar')
        assert h.status       == 'starting'
        assert h.ticks_total  == 0
        assert h.tick_lag_secs is None
        assert h.uptime_secs   is None

    def test_tick_lag_despues_de_tick(self):
        h = SourceHealth(source_id='etrade_ar')
        h.last_tick_at = time.monotonic() - 5.0
        lag = h.tick_lag_secs
        assert lag is not None
        assert 4.5 < lag < 6.0

    def test_is_stale_sin_ticks(self):
        h = SourceHealth(source_id='etrade_ar')
        assert h.is_stale(stale_secs=60.0) is False

    def test_is_stale_con_lag_alto(self):
        h = SourceHealth(source_id='etrade_ar')
        h.last_tick_at = time.monotonic() - 120.0
        assert h.is_stale(stale_secs=60.0) is True

    def test_is_stale_con_lag_bajo(self):
        h = SourceHealth(source_id='etrade_ar')
        h.last_tick_at = time.monotonic() - 5.0
        assert h.is_stale(stale_secs=60.0) is False

    def test_to_dict(self):
        h = SourceHealth(source_id='etrade_ar')
        d = h.to_dict()
        assert d['source_id']   == 'etrade_ar'
        assert d['status']      == 'starting'
        assert d['ticks_total'] == 0


class TestHealthMonitor:

    def test_register_fuente(self):
        m = HealthMonitor()
        m.register('etrade_ar')
        h = m.get('etrade_ar')
        assert h is not None
        assert h.status == 'starting'

    def test_on_connected(self):
        m = HealthMonitor()
        m.on_connected('etrade_ar')
        assert m.get('etrade_ar').status == 'connected'

    def test_on_disconnected(self):
        m = HealthMonitor()
        m.on_connected('etrade_ar')
        m.on_disconnected('etrade_ar', 'timeout')
        h = m.get('etrade_ar')
        assert h.status     == 'disconnected'
        assert h.last_error == 'timeout'

    def test_on_error_incrementa_contador(self):
        m = HealthMonitor()
        m.on_error('etrade_ar', 'conn refused')
        m.on_error('etrade_ar', 'timeout')
        assert m.get('etrade_ar').errors_total == 2

    def test_on_tick_actualiza_contador(self):
        m = HealthMonitor()
        m.on_connected('etrade_ar')
        m.on_tick('etrade_ar')
        m.on_tick('etrade_ar')
        h = m.get('etrade_ar')
        assert h.ticks_total  == 2
        assert h.last_tick_at is not None

    def test_on_tick_crea_fuente_si_no_existe(self):
        m = HealthMonitor()
        m.on_tick('nueva_fuente')
        assert m.get('nueva_fuente') is not None

    def test_check_stale_marca_fuente(self):
        m = HealthMonitor(stale_secs=1.0)
        m.on_connected('etrade_ar')
        m.on_tick('etrade_ar')
        # Simulamos que el ultimo tick fue hace mucho.
        m.get('etrade_ar').last_tick_at = time.monotonic() - 10.0
        stale = m.check_stale()
        assert 'etrade_ar' in stale
        assert m.get('etrade_ar').status == 'stale'

    def test_check_stale_no_marca_fuente_activa(self):
        m = HealthMonitor(stale_secs=60.0)
        m.on_connected('etrade_ar')
        m.on_tick('etrade_ar')
        stale = m.check_stale()
        assert stale == []
        assert m.get('etrade_ar').status == 'connected'

    def test_on_tick_recupera_fuente_stale(self):
        m = HealthMonitor(stale_secs=1.0)
        m.on_connected('etrade_ar')
        m.get('etrade_ar').status = 'stale'
        m.on_tick('etrade_ar')
        assert m.get('etrade_ar').status == 'connected'

    def test_overall_status_starting(self):
        m = HealthMonitor()
        assert m.overall_status == 'starting'

    def test_overall_status_ok(self):
        m = HealthMonitor()
        m.on_connected('etrade_ar')
        assert m.overall_status == 'ok'

    def test_overall_status_degraded(self):
        m = HealthMonitor()
        m.on_disconnected('etrade_ar', 'error')
        assert m.overall_status == 'degraded'

    def test_get_all(self):
        m = HealthMonitor()
        m.register('etrade_ar')
        m.register('yfinance')
        assert len(m.get_all()) == 2

    def test_uptime_secs(self):
        m = HealthMonitor()
        time.sleep(0.05)
        assert m.uptime_secs >= 0.04


# ── Tests RateCounter ─────────────────────────────────────────────────────────

class TestRateCounter:

    def test_total_incrementa(self):
        c = RateCounter()
        c.increment()
        c.increment()
        assert c.total == 2

    def test_rate_inicial_cero(self):
        c = RateCounter()
        assert c.rate == 0.0

    def test_rate_con_eventos(self):
        c = RateCounter(_window_secs=10.0)
        for _ in range(5):
            c.increment()
        assert c.rate > 0.0


# ── Tests MDSMetrics ──────────────────────────────────────────────────────────

class TestMDSMetrics:

    def test_tick_received(self):
        m = MDSMetrics()
        m.tick_received('etrade_ar')
        m.tick_received('etrade_ar')
        snap = m.snapshot()
        assert snap['ticks']['etrade_ar']['total'] == 2

    def test_tick_filtered(self):
        m = MDSMetrics()
        m.tick_received('etrade_ar')
        m.tick_filtered('etrade_ar')
        snap = m.snapshot()
        assert snap['ticks']['etrade_ar']['filtered'] == 1

    def test_bar_emitted(self):
        m = MDSMetrics()
        m.bar_emitted('GGAL', '1m', is_gap=False)
        m.bar_emitted('GGAL', '1m', is_gap=True)
        snap = m.snapshot()
        assert snap['bars']['GGAL/1m']['total'] == 2
        assert snap['bars']['GGAL/1m']['gaps']  == 1

    def test_ws_clients(self):
        m = MDSMetrics()
        m.ws_client_connected()
        m.ws_client_connected()
        assert m.ws_clients_connected == 2
        m.ws_client_disconnected()
        assert m.ws_clients_connected == 1

    def test_ws_client_disconnected_no_baja_de_cero(self):
        m = MDSMetrics()
        m.ws_client_disconnected()
        assert m.ws_clients_connected == 0

    def test_csv_written(self):
        m = MDSMetrics()
        m.csv_written('ticks', 100)
        m.csv_written('ticks', 50)
        m.csv_written('bars', 10)
        snap = m.snapshot()
        assert snap['csv_rows_written']['ticks'] == 150
        assert snap['csv_rows_written']['bars']  == 10

    def test_snapshot_tiene_uptime(self):
        m = MDSMetrics()
        snap = m.snapshot()
        assert 'uptime_secs' in snap
        assert snap['uptime_secs'] >= 0.0

    def test_snapshot_estructura_completa(self):
        m = MDSMetrics()
        snap = m.snapshot()
        required = {
            'uptime_secs', 'ticks', 'bars',
            'ws_clients_connected', 'ws_messages_sent', 'csv_rows_written',
        }
        assert required.issubset(snap.keys())
        

