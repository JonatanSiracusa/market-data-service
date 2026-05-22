"""Tests del AggressorClassifier (Lee-Ready)."""

from __future__ import annotations

import pytest

from src.core.aggressor_classifier import AggressorClassifier
from tests.conftest import make_tick


@pytest.fixture
def clf() -> AggressorClassifier:
    return AggressorClassifier()


# ─── Clasificacion por spread (confianza 'quote') ─────────────────────────────

def test_price_above_ask_is_buy(clf):
    t = make_tick(price=286.00, bid_price=285.80, ask_price=285.90)
    r = clf.classify(t)
    assert r.aggressor_side == 'buy'
    assert r.aggressor_confidence == 'quote'


def test_price_at_ask_is_buy(clf):
    t = make_tick(price=285.90, bid_price=285.80, ask_price=285.90)
    r = clf.classify(t)
    assert r.aggressor_side == 'buy'
    assert r.aggressor_confidence == 'quote'


def test_price_below_bid_is_sell(clf):
    t = make_tick(price=285.70, bid_price=285.80, ask_price=285.90)
    r = clf.classify(t)
    assert r.aggressor_side == 'sell'
    assert r.aggressor_confidence == 'quote'


def test_price_at_bid_is_sell(clf):
    t = make_tick(price=285.80, bid_price=285.80, ask_price=285.90)
    r = clf.classify(t)
    assert r.aggressor_side == 'sell'
    assert r.aggressor_confidence == 'quote'


# ─── Tick rule dentro del spread ──────────────────────────────────────────────

def test_inside_spread_rising_is_buy(clf):
    t1 = make_tick(price=285.80, bid_price=285.70, ask_price=285.90, offset_secs=0)
    t2 = make_tick(price=285.85, bid_price=285.75, ask_price=285.95, offset_secs=1)
    clf.classify(t1)  # establece prev_price
    r = clf.classify(t2)
    assert r.aggressor_side == 'buy'
    assert r.aggressor_confidence == 'tick'


def test_inside_spread_falling_is_sell(clf):
    t1 = make_tick(price=285.85, bid_price=285.75, ask_price=285.95, offset_secs=0)
    t2 = make_tick(price=285.80, bid_price=285.70, ask_price=285.90, offset_secs=1)
    clf.classify(t1)
    r = clf.classify(t2)
    assert r.aggressor_side == 'sell'
    assert r.aggressor_confidence == 'tick'


def test_inside_spread_same_price_inherits_last(clf):
    # Secuencia: buy → mismo precio → debe heredar 'buy'.
    t1 = make_tick(price=285.90, bid_price=285.80, ask_price=285.90, offset_secs=0)
    t2 = make_tick(price=285.85, bid_price=285.75, ask_price=285.95, offset_secs=1)
    t3 = make_tick(price=285.85, bid_price=285.75, ask_price=285.95, offset_secs=2)
    clf.classify(t1)   # buy (al ask)
    clf.classify(t2)   # tick rule: precio cayo → sell
    r = clf.classify(t3)  # mismo precio que t2 → hereda 'sell'
    assert r.aggressor_side == 'sell'
    assert r.aggressor_confidence == 'tick'


# ─── Tick rule puro (sin bid/ask) ─────────────────────────────────────────────

def test_no_quote_rising_is_buy(clf):
    t1 = make_tick(price=285.80, offset_secs=0)
    t2 = make_tick(price=285.90, offset_secs=1)
    clf.classify(t1)
    r = clf.classify(t2)
    assert r.aggressor_side == 'buy'
    assert r.aggressor_confidence == 'tick'


def test_no_quote_falling_is_sell(clf):
    t1 = make_tick(price=285.90, offset_secs=0)
    t2 = make_tick(price=285.80, offset_secs=1)
    clf.classify(t1)
    r = clf.classify(t2)
    assert r.aggressor_side == 'sell'
    assert r.aggressor_confidence == 'tick'


def test_no_prev_price_is_unknown(clf):
    t = make_tick(price=285.80)
    r = clf.classify(t)
    assert r.aggressor_side == 'unknown'
    assert r.aggressor_confidence == 'tick'


def test_no_prev_price_no_quote_is_unknown(clf):
    t = make_tick(price=285.80)
    r = clf.classify(t)
    assert r.aggressor_side == 'unknown'


# ─── Estado por simbolo ───────────────────────────────────────────────────────

def test_state_is_per_symbol(clf):
    """Dos simbolos distintos no comparten estado."""
    tg = make_tick(price=285.80, symbol='GGAL', offset_secs=0)
    ty = make_tick(price=1200.0, symbol='YPFD', offset_secs=0)
    clf.classify(tg)
    clf.classify(ty)

    tg2 = make_tick(price=285.90, symbol='GGAL', offset_secs=1)
    ty2 = make_tick(price=1190.0, symbol='YPFD', offset_secs=1)

    rg = clf.classify(tg2)
    ry = clf.classify(ty2)

    assert rg.aggressor_side == 'buy'
    assert ry.aggressor_side == 'sell'


def test_reset_clears_state(clf):
    t1 = make_tick(price=285.80, offset_secs=0)
    clf.classify(t1)
    clf.reset('GGAL')
    t2 = make_tick(price=285.90, offset_secs=1)
    r = clf.classify(t2)
    # Sin prev_price (fue reseteado), tick rule retorna 'unknown'.
    assert r.aggressor_side == 'unknown'


# ─── El tick original no se modifica ──────────────────────────────────────────

def test_original_tick_not_mutated(clf):
    t = make_tick(price=285.90, bid_price=285.80, ask_price=285.90)
    result = clf.classify(t)
    # El tick original debe seguir siendo 'unknown'.
    assert t.aggressor_side == 'unknown'
    assert result.aggressor_side == 'buy'
    assert result is not t

