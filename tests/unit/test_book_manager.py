"""Tests de BookManager."""

from __future__ import annotations

import dataclasses
import pytest

from src.core.book_manager import BookManager
from src.contracts import BookSnapshot
from tests.conftest import make_tick, ts


@pytest.fixture
def bm() -> BookManager:
    return BookManager()


def make_l2_update(bm, symbol='GGAL', offset=0,
                   bids=None, asks=None):
    bids = bids or [(285.80, 30_000), (285.70, 20_000)]
    asks = asks or [(285.90, 25_000), (286.00, 15_000)]
    return bm.update_l2(symbol=symbol, timestamp=ts(offset),
                        bids=bids, asks=asks)


# ─── update_from_tick ─────────────────────────────────────────────────────────

def test_tick_with_bid_ask_emits_snapshot(bm):
    t = make_tick(price=285.90, bid_price=285.80, ask_price=285.90,
                  bid_size=30_000, ask_size=20_000)
    snap = bm.update_from_tick(t)
    assert snap is not None
    assert snap.symbol == 'GGAL'
    assert snap.best_bid.price == pytest.approx(285.80)
    assert snap.best_ask.price == pytest.approx(285.90)


def test_tick_without_bid_ask_returns_none(bm):
    t = make_tick(price=285.90)
    assert bm.update_from_tick(t) is None


def test_same_book_returns_none(bm):
    t = make_tick(price=285.90, bid_price=285.80, ask_price=285.90,
                  bid_size=30_000, ask_size=20_000)
    bm.update_from_tick(t)
    snap = bm.update_from_tick(t)
    assert snap is None


def test_changed_book_emits_snapshot(bm):
    t1 = make_tick(price=285.90, bid_price=285.80, ask_price=285.90,
                   bid_size=30_000, ask_size=20_000, offset_secs=0)
    t2 = make_tick(price=285.90, bid_price=285.85, ask_price=285.90,
                   bid_size=10_000, ask_size=20_000, offset_secs=1)
    bm.update_from_tick(t1)
    snap = bm.update_from_tick(t2)
    assert snap is not None
    assert snap.best_bid.price == pytest.approx(285.85)


# ─── update_l2 ───────────────────────────────────────────────────────────────

def test_l2_update_emits_snapshot(bm):
    snap = make_l2_update(bm)
    assert snap is not None


def test_l2_bids_sorted_descending(bm):
    snap = bm.update_l2('GGAL', ts(0),
                         bids=[(285.70, 10_000), (285.90, 5_000), (285.80, 8_000)],
                         asks=[(286.00, 10_000)])
    prices = [lvl.price for lvl in snap.bids]
    assert prices == sorted(prices, reverse=True)


def test_l2_asks_sorted_ascending(bm):
    snap = bm.update_l2('GGAL', ts(0),
                         bids=[(285.80, 10_000)],
                         asks=[(286.20, 5_000), (286.00, 10_000), (286.10, 8_000)])
    prices = [lvl.price for lvl in snap.asks]
    assert prices == sorted(prices)


def test_l2_max_5_levels(bm):
    bids = [(285.90 - i * 0.10, 10_000) for i in range(10)]
    asks = [(286.00 + i * 0.10, 10_000) for i in range(10)]
    snap = bm.update_l2('GGAL', ts(0), bids=bids, asks=asks)
    assert len(snap.bids) == 5
    assert len(snap.asks) == 5


def test_l2_identical_update_returns_none(bm):
    bids = [(285.80, 30_000)]
    asks = [(285.90, 25_000)]
    bm.update_l2('GGAL', ts(0), bids=bids, asks=asks)
    snap = bm.update_l2('GGAL', ts(1), bids=bids, asks=asks)
    assert snap is None


# ─── Metricas derivadas ───────────────────────────────────────────────────────

def test_spread_calculated(bm):
    snap = make_l2_update(bm,
        bids=[(285.80, 10_000)],
        asks=[(285.90, 10_000)])
    assert snap.spread == pytest.approx(0.10)


def test_mid_price_calculated(bm):
    snap = make_l2_update(bm,
        bids=[(285.80, 10_000)],
        asks=[(285.90, 10_000)])
    assert snap.mid_price == pytest.approx(285.85)


def test_depth_calculated(bm):
    snap = make_l2_update(bm,
        bids=[(285.80, 10_000), (285.70, 20_000)],
        asks=[(285.90, 15_000)])
    assert snap.bid_depth == pytest.approx(30_000)
    assert snap.ask_depth == pytest.approx(15_000)


# ─── latest() ────────────────────────────────────────────────────────────────

def test_latest_returns_last_snapshot(bm):
    assert bm.latest('GGAL') is None
    make_l2_update(bm)
    assert bm.latest('GGAL') is not None


def test_latest_per_symbol(bm):
    make_l2_update(bm, symbol='GGAL')
    assert bm.latest('YPFD') is None

