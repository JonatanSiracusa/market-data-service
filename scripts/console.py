# -*- coding: utf-8 -*-
"""
MDS Console -- live terminal monitor.

Se ve como la imagen terminal_screenshot del README:
  - Ticks con precio en blanco, aggressor en verde/rojo
  - Barras en cajas cyan con OHLCV + order flow coloreado
  - Footprint en cajas magenta con niveles y POC
  - Alertas de divergencia con fondo destacado

Uso:
    python scripts/console.py --symbol GGAL --tf 1m
    python scripts/console.py --symbol GGAL --tf 5m --no-ticks
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

try:
    from colorama import Fore, Back, Style, init as colorama_init
    colorama_init(autoreset=True)
except ImportError:
    print('Instalar colorama: pip install colorama')
    sys.exit(1)

# ── Colores ───────────────────────────────────────────────────────────────────
G  = Fore.GREEN  + Style.BRIGHT   # buy
R  = Fore.RED    + Style.BRIGHT   # sell
Y  = Fore.YELLOW + Style.BRIGHT   # POC / delta negativo
C  = Fore.CYAN   + Style.BRIGHT   # cajas de barra
M  = Fore.MAGENTA+ Style.BRIGHT   # cajas de footprint
W  = Style.BRIGHT                  # precio / simbolo
D  = Fore.WHITE  + Style.DIM      # muted
B  = Style.BRIGHT
E  = Style.RESET_ALL

def _g(s):   return f'{G}{s}{E}'
def _r(s):   return f'{R}{s}{E}'
def _y(s):   return f'{Y}{s}{E}'
def _c(s):   return f'{C}{s}{E}'
def _m(s):   return f'{M}{s}{E}'
def _w(s):   return f'{W}{s}{E}'
def _d(s):   return f'{D}{s}{E}'
def _b(s):   return f'{B}{s}{E}'

# ── Formato numérico ──────────────────────────────────────────────────────────
def fv(n):
    if n is None: return '--'
    a = abs(n)
    if a >= 1_000_000: return f'{n/1_000_000:.2f}M'
    if a >= 1_000:     return f'{n/1_000:.1f}k'
    return f'{n:.0f}'

def fd(n):
    s = fv(abs(n))
    return _g(f'+{s}') if n >= 0 else _r(f'-{s}')

def fpct(bv, vol):
    if not vol: return ''
    bp = bv / vol * 100
    sp = 100 - bp
    arrow = _g('▲') if bp > sp else _r('▼')
    return f'buy={_g(f"{bp:.0f}%")}  sell={_r(f"{sp:.0f}%")}  {arrow}'

def local_t(iso):
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(iso).astimezone()
        return dt.strftime('%H:%M:%S')
    except Exception:
        return iso[:8]

# ── TICK ─────────────────────────────────────────────────────────────────────
def print_tick(m, show):
    if not show: return
    side  = m.get('side', 'unknown')
    conf  = m.get('confidence', '')
    price = m.get('price', 0)
    size  = m.get('size', 0)
    bid   = m.get('bid')
    ask   = m.get('ask')
    ts    = local_t(m.get('ts', ''))
    sym   = m.get('symbol', '')

    # Precio y simbolo: siempre bold blanco
    price_s = _w(f'{price:.2f}')
    sym_s   = _w(sym)
    size_s  = fv(size)

    # bid/ask muted
    bid_s = _d(f'bid={bid:.2f}') if bid else _d('bid=--')
    ask_s = _d(f'ask={ask:.2f}') if ask else _d('ask=--')

    # aggressor: verde si buy, rojo si sell, dim si unknown
    if side == 'buy':
        agg_s = _g(f'buy({conf})')
    elif side == 'sell':
        agg_s = _r(f'sell({conf})')
    else:
        agg_s = _d('unknown')

    print(
        f'  {_d("[TICK]")} {sym_s}  '
        f'price={price_s}  size={size_s}  '
        f'{bid_s}  {ask_s}  '
        f'aggressor={agg_s}  '
        f'{_d(ts)}'
    )

# ── BARRA ────────────────────────────────────────────────────────────────────
_W = 67  # ancho interior de la caja

def print_bar(m):
    sym = _w(m.get('symbol', ''))
    tf  = _c(m.get('tf', ''))
    ts  = local_t(m.get('ts', ''))
    o   = m.get('open',  0)
    h   = m.get('high',  0)
    lo  = m.get('low',   0)
    c   = m.get('close', 0)
    vol = m.get('volume', 0)
    bv  = m.get('buy_volume', 0)
    sv  = m.get('sell_volume', 0)
    d   = m.get('delta', 0)
    cd  = m.get('cumulative_delta', 0)
    dh  = m.get('delta_high', 0)
    dl  = m.get('delta_low',  0)
    tk  = m.get('tick_count', 0)
    gap = m.get('is_gap', False)

    border = _c('-' * _W)

    print()
    print(_c(f'-- {sym}  {tf}  {ts}  ' + '-' * 36))
    print(
        f'  O={o:.2f}  '
        f'H={_g(f"{h:.2f}")}  '
        f'L={_r(f"{lo:.2f}")}  '
        f'C={_w(f"{c:.2f}")}  '
        f'vol={_w(fv(vol))}  ticks={tk}'
    )
    print(
        f'  {fpct(bv, vol)}  {fd(d)}  cum {fd(cd)}'
    )
    print(
        _d(f'  delta_high={fv(dh)}  delta_low={fv(dl)}  is_gap={gap}')
    )
    print(_c('-' * _W))

# ── FOOTPRINT ─────────────────────────────────────────────────────────────────
def print_footprint(m):
    sym    = _w(m.get('symbol', ''))
    tf     = _m(m.get('tf', ''))
    ts     = local_t(m.get('ts', ''))
    levels = m.get('levels', [])
    poc    = m.get('bar_poc')
    stack  = len(m.get('stacked_imbalances', []))
    absorb = len(m.get('absorption_levels', []))
    auction= m.get('unfinished_auction') is not None
    eff    = m.get('delta_efficiency', 0) or 0

    poc_s = _y(f'{poc:.2f}') if poc else '--'

    print(_m(f'-- FP  {sym}  {tf}  {ts}  ' + '-' * 30))
    print(
        f'  {len(levels)} price levels  '
        f'POC={poc_s}  '
        f'delta_efficiency={fd(eff)}'
    )
    print(
        _d(f'  stacked_imbalances={stack}  '
           f'absorption_levels={absorb}  '
           f'unfinished_auction={auction}')
    )
    print(_m('-' * _W))

# ── DIVERGENCIA ───────────────────────────────────────────────────────────────
def print_divergence(m):
    div_type  = m.get('div_type', 'regular').upper()
    direction = m.get('direction', '')
    sym   = m.get('symbol', '')
    tf    = m.get('timeframe', m.get('tf', ''))
    ts    = local_t(m.get('timestamp', m.get('ts', '')))
    detail= m.get('detail', '')

    tag_col = _g if direction == 'bullish' else _r
    tag     = tag_col(f'{div_type} {direction.upper()}')

    # Linea destacada con fondo amarillo
    alert_prefix = f'{Back.YELLOW}{Fore.BLACK}{Style.BRIGHT} >> DIV {E}'

    print()
    print(
        f'{alert_prefix}  {tag}  '
        f'{_w(sym)}/{_c(tf)}  '
        f'{_d(ts)} -- {detail}'
    )
    print()

# ── WEBSOCKET ─────────────────────────────────────────────────────────────────
async def run(args):
    try:
        import websockets
    except ImportError:
        print('Instalar: pip install websockets')
        return

    url = f'ws://{args.host}:{args.port}/ws'
    sym = args.symbol.upper()
    tf  = args.tf

    print(f'\n{"=" * 60}')
    print(f'  {_b("MDS Console")}')
    print(f'  Simbolo  : {_w(sym)}')
    print(f'  Timeframe: {_c(tf)}')
    print(f'  Server   : {_d(url)}')
    print(f'{"=" * 60}\n')

    bars = ticks = 0
    delay = 3

    while True:
        try:
            async with websockets.connect(url) as ws:
                print(_d(f'Conectado. Suscribiendo {sym}/{tf}...'))

                await ws.send(json.dumps({
                    'action': 'subscribe', 'symbol': sym, 'tf': tf,
                    'types': ['bar', 'orderflow', 'footprint', 'divergence'],
                }))
                await ws.send(json.dumps({
                    'action': 'subscribe', 'symbol': sym, 'tf': None,
                    'types': ['tick'],
                }))
                delay = 3

                async for raw in ws:
                    try:
                        m = json.loads(raw)
                    except Exception:
                        continue

                    t   = m.get('type', '')
                    ms  = m.get('symbol', '')
                    mtf = m.get('tf', '')

                    if t in ('status', 'pong', 'error'): continue

                    if t == 'tick' and ms == sym:
                        ticks += 1
                        print_tick(m, args.show_ticks)

                    elif t in ('bar', 'historical') and ms == sym and mtf == tf:
                        if t == 'historical' and not args.show_history: continue
                        bars += 1
                        print_bar(m)

                    elif t == 'footprint' and ms == sym and mtf == tf:
                        if args.show_footprint:
                            print_footprint(m)

                    elif t == 'divergence' and ms == sym:
                        print_divergence(m)

        except (ConnectionRefusedError, OSError):
            print(f'\n{_r("Desconectado.")} Reintentando en {delay}s...')
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

        except KeyboardInterrupt:
            print(f'\n\n  Barras : {bars}  |  Ticks : {ticks}\n')
            break

# ── CLI ───────────────────────────────────────────────────────────────────────
def parse_args():
    p = argparse.ArgumentParser(description='MDS Console')
    p.add_argument('--symbol',       default='GGAL')
    p.add_argument('--tf',           default='1m')
    p.add_argument('--host',         default='localhost')
    p.add_argument('--port',         default=8001, type=int)
    p.add_argument('--no-ticks',     action='store_true')
    p.add_argument('--no-footprint', action='store_true')
    p.add_argument('--show-history', action='store_true')
    a = p.parse_args()
    a.show_ticks     = not a.no_ticks
    a.show_footprint = not a.no_footprint
    return a

if __name__ == '__main__':
    asyncio.run(run(parse_args()))
    

	