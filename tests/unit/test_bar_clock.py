"""Tests de BarClock."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from src.core.bar_clock import BarClock


@pytest.mark.asyncio
async def test_clock_calls_handlers():
    clock = BarClock(interval_secs=0.05)
    calls = []
    clock.register(lambda now: calls.append(now))

    task = asyncio.create_task(clock.run())
    await asyncio.sleep(0.18)
    clock.stop()
    await task

    # En 0.18s con intervalo 0.05s esperamos al menos 2 llamadas.
    assert len(calls) >= 2
    assert all(isinstance(c, datetime) for c in calls)
    assert all(c.tzinfo == timezone.utc for c in calls)


@pytest.mark.asyncio
async def test_clock_calls_multiple_handlers():
    clock = BarClock(interval_secs=0.05)
    calls_a, calls_b = [], []
    clock.register(lambda now: calls_a.append(now))
    clock.register(lambda now: calls_b.append(now))

    task = asyncio.create_task(clock.run())
    await asyncio.sleep(0.12)
    clock.stop()
    await task

    assert len(calls_a) >= 1
    assert len(calls_b) >= 1
    assert len(calls_a) == len(calls_b)


@pytest.mark.asyncio
async def test_clock_stops_on_stop():
    clock = BarClock(interval_secs=0.05)
    calls = []
    clock.register(lambda now: calls.append(now))

    task = asyncio.create_task(clock.run())
    await asyncio.sleep(0.12)
    clock.stop()
    await task
    count_at_stop = len(calls)

    await asyncio.sleep(0.12)
    assert len(calls) == count_at_stop


@pytest.mark.asyncio
async def test_clock_handler_exception_does_not_crash():
    clock = BarClock(interval_secs=0.05)
    good_calls = []

    def bad_handler(now):
        raise RuntimeError('error de prueba')

    clock.register(bad_handler)
    clock.register(lambda now: good_calls.append(now))

    task = asyncio.create_task(clock.run())
    await asyncio.sleep(0.12)
    clock.stop()
    await task

    # El handler bueno debe seguir llamandose a pesar del error del malo.
    assert len(good_calls) >= 1


def test_register_and_unregister():
    clock = BarClock()
    handler = MagicMock()
    clock.register(handler)
    assert clock.handler_count == 1
    clock.unregister(handler)
    assert clock.handler_count == 0

