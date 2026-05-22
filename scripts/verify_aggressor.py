# -*- coding: utf-8 -*-
"""
Verificacion del aggressor side post-rueda.

Lee el CSV de ticks del dia y produce un reporte de calidad
de la clasificacion Lee-Ready. Util para detectar problemas
con el bid/ask del DDE o con el clasificador.

Uso:
    python scripts/verify_aggressor.py --date 2026-05-19
    python scripts/verify_aggressor.py --date 2026-05-19 --symbol GGAL --show-errors
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

try:
    from colorama import Fore, Style, init as colorama_init
    colorama_init(autoreset=True)
    G = Fore.GREEN + Style.BRIGHT
    R = Fore.RED   + Style.BRIGHT
    Y = Fore.YELLOW
    C = Fore.CYAN
    D = Fore.WHITE + Style.DIM
    B = Style.BRIGHT
    E = Style.RESET_ALL
except ImportError:
    G = R = Y = C = D = B = E = ''


def fmt(n: float) -> str:
    if abs(n) >= 1e6: return f'{n/1e6:.2f}M'
    if abs(n) >= 1e3: return f'{n/1e3:.1f}k'
    return f'{n:.0f}'


def bar(pct: float, width: int = 30) -> str:
    filled = round(pct / 100 * width)
    return '█' * filled + '░' * (width - filled)


def analyze(path: Path, show_errors: bool = False) -> None:
    rows = []
    try:
        with open(path, encoding='utf-8-sig') as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        print(f'{R}No encontrado:{E} {path}')
        sys.exit(1)

    if not rows:
        print(f'{Y}Sin datos en {path}{E}')
        sys.exit(0)

    total = len(rows)

    # ── Distribucion de aggressor_side ──────────────────────────────────────
    sides = Counter(r.get('aggressor_side', 'unknown') for r in rows)
    confs = Counter(r.get('aggressor_confidence', 'unknown') for r in rows)

    # ── Disponibilidad de bid/ask ────────────────────────────────────────────
    has_bid = sum(1 for r in rows if r.get('bid_price', '').strip())
    has_ask = sum(1 for r in rows if r.get('ask_price', '').strip())

    # ── Verificacion Lee-Ready ───────────────────────────────────────────────
    # Comprueba que la clasificacion 'quote' sea coherente con bid/ask
    mismatches = []
    spreads    = []
    zero_spread= 0

    for r in rows:
        try:
            price = float(r['price'])
            bid   = float(r['bid_price'])
            ask   = float(r['ask_price'])
        except (ValueError, KeyError):
            continue

        spread = ask - bid
        spreads.append(spread)
        if spread <= 0:
            zero_spread += 1

        side = r.get('aggressor_side', '')
        conf = r.get('aggressor_confidence', '')

        if conf != 'quote':
            continue

        spread = ask - bid
        if spread <= 0:
            # Spread cero: tick rule es correcto, no es un mismatch
            continue

        # Con confianza 'quote' y spread positivo, Lee-Ready dice:
        if price >= ask and side != 'buy':
            mismatches.append(r)
        elif price <= bid and side != 'sell':
            mismatches.append(r)

    # ── Volumen por lado ─────────────────────────────────────────────────────
    buy_vol  = sum(float(r.get('size',0)) for r in rows if r.get('aggressor_side')=='buy')
    sell_vol = sum(float(r.get('size',0)) for r in rows if r.get('aggressor_side')=='sell')
    unk_vol  = sum(float(r.get('size',0)) for r in rows if r.get('aggressor_side')=='unknown')
    total_vol = buy_vol + sell_vol + unk_vol

    # ── Reporte ──────────────────────────────────────────────────────────────
    print(f'\n{B}{"="*60}{E}')
    print(f'  {B}Verificacion Aggressor Side{E}')
    print(f'  {D}Archivo: {path}{E}')
    print(f'  {D}Ticks:   {total:,}{E}')
    print(f'{"="*60}{E}\n')

    # Disponibilidad
    bid_pct = has_bid / total * 100
    ask_pct = has_ask / total * 100
    bid_col = G if bid_pct > 95 else Y if bid_pct > 80 else R
    ask_col = G if ask_pct > 95 else Y if ask_pct > 80 else R
    print(f'  {B}Disponibilidad bid/ask:{E}')
    print(f'    Bid: {bid_col}{has_bid:,}/{total:,} ({bid_pct:.1f}%){E}')
    print(f'    Ask: {ask_col}{has_ask:,}/{total:,} ({ask_pct:.1f}%){E}')

    # Spread
    if spreads:
        avg_sp = sum(spreads) / len(spreads)
        sp_col = G if zero_spread < total * 0.01 else Y
        print(f'\n  {B}Spread bid/ask:{E}')
        print(f'    Promedio:  {avg_sp:.2f}  |  '
              f'Min: {min(spreads):.2f}  |  Max: {max(spreads):.2f}')
        print(f'    Spread cero/negativo: '
              f'{sp_col}{zero_spread} ({zero_spread/total*100:.1f}%){E}')

    # Distribucion de sides
    buy_n  = sides.get('buy', 0)
    sell_n = sides.get('sell', 0)
    unk_n  = sides.get('unknown', 0)
    buy_pct  = buy_n  / total * 100
    sell_pct = sell_n / total * 100
    unk_pct  = unk_n  / total * 100

    unk_col = G if unk_pct < 5 else Y if unk_pct < 20 else R

    print(f'\n  {B}Distribucion (ticks):{E}')
    print(f'    {G}Buy  {E}: {buy_n:6,} ({buy_pct:5.1f}%)  {G}{bar(buy_pct)}{E}')
    print(f'    {R}Sell {E}: {sell_n:6,} ({sell_pct:5.1f}%)  {R}{bar(sell_pct)}{E}')
    if unk_n:
        print(f'    {unk_col}Unkn {E}: {unk_n:6,} ({unk_pct:5.1f}%)  {unk_col}{bar(unk_pct)}{E}')

    # Distribucion de volumen
    if total_vol > 0:
        bvp = buy_vol / total_vol * 100
        svp = sell_vol / total_vol * 100
        print(f'\n  {B}Distribucion (volumen nominal):{E}')
        print(f'    {G}Buy  {E}: {fmt(buy_vol):>8}  ({bvp:.1f}%)')
        print(f'    {R}Sell {E}: {fmt(sell_vol):>8}  ({svp:.1f}%)')
        delta = buy_vol - sell_vol
        delta_col = G if delta >= 0 else R
        sign   = '+' if delta >= 0 else ''
        print(f'    Delta sesion: {delta_col}{sign}{fmt(delta)}{E}')

    # Confianza
    q_n = confs.get('quote', 0)
    t_n = confs.get('tick', 0)
    print(f'\n  {B}Confianza (Lee-Ready):{E}')
    print(f'    Quote (precio vs bid/ask): {G}{q_n:,} ({q_n/total*100:.1f}%){E}')
    print(f'    Tick  (precio vs prev):    {Y}{t_n:,} ({t_n/total*100:.1f}%){E}')

    # Mismatches
    mm_col = G if not mismatches else R
    print(f'\n  {B}Verificacion Lee-Ready:{E}')
    print(f'    Mismatches (quote+bid/ask): '
          f'{mm_col}{len(mismatches):,} ({len(mismatches)/total*100:.2f}%){E}')

    if mismatches and show_errors:
        print(f'\n  {R}Primeros {min(10,len(mismatches))} errores:{E}')
        for r in mismatches[:10]:
            print(f'    ts={r["timestamp"][:19]}  '
                  f'price={r["price"]}  bid={r["bid_price"]}  '
                  f'ask={r["ask_price"]}  side={r["aggressor_side"]}')

    # Veredicto final
    print(f'\n  {B}Veredicto:{E}')
    issues = []
    if bid_pct < 80:  issues.append('Bid/ask frecuentemente ausente')
    if unk_pct > 20:  issues.append(f'Unknown alto ({unk_pct:.1f}%)')
    if mismatches:    issues.append(f'{len(mismatches)} clasificaciones incorrectas')
    if zero_spread > total * 0.05:
        issues.append(f'Spread cero en {zero_spread/total*100:.1f}% de los ticks')

    if not issues:
        print(f'    {G}OK — clasificacion correcta en todos los ticks.{E}')
    else:
        for iss in issues:
            print(f'    {R}PROBLEMA: {iss}{E}')

    print()


def main() -> None:
    p = argparse.ArgumentParser(description='Verificacion aggressor side')
    p.add_argument('--date',        default=str(date.today()),
                   help='Fecha YYYY-MM-DD (default: hoy)')
    p.add_argument('--symbol',      default='GGAL')
    p.add_argument('--data-dir',    default='data')
    p.add_argument('--show-errors', action='store_true',
                   help='Mostrar los primeros 10 errores de clasificacion')
    args = p.parse_args()

    path = Path(args.data_dir) / 'ticks' / args.symbol / f'{args.date}.csv'
    analyze(path, show_errors=args.show_errors)


if __name__ == '__main__':
    main()
    
	