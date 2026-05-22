# -*- coding: utf-8 -*-
"""
Resample de barras OHLCV a timeframes mayores.

Fuentes soportadas:
  - Barras CSV de cualquier TF menor al target  (source_tf < target_tf)
  - Ticks CSV  (recupera order flow real: buy_vol, sell_vol, delta, cum_delta)

Timeframes soportados: 1m, 3m, 5m, 10m, 15m, 30m, 1h, 2h, 4h, 1d, 1w

Uso:
    # Desde barras de 1m → 5m, 15m, 1h
    python scripts/resample_bars.py --symbol GGAL --date 2026-05-20 \\
        --source 1m --targets 5m 15m 1h

    # Desde barras de 5m → 30m, 1d
    python scripts/resample_bars.py --symbol GGAL --date 2026-05-20 \\
        --source 5m --targets 30m 1d

    # Desde ticks (order flow real) → cualquier TF
    python scripts/resample_bars.py --symbol GGAL --date 2026-05-20 \\
        --source ticks --targets 5m 15m 30m 1h

    # Multiples simbolos
    python scripts/resample_bars.py --symbol GGAL YPFD --date 2026-05-20 \\
        --source ticks --targets 5m 15m
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

# ── Constantes de timeframes ──────────────────────────────────────────────────

TF_SECONDS: dict[str, int] = {
    '1m':  60,    '3m':  180,   '5m':  300,   '10m': 600,
    '15m': 900,   '30m': 1800,  '1h':  3600,  '2h':  7200,
    '4h':  14400, '1d':  86400, '1w':  604800,
}

BAR_COLUMNS = [
    'timestamp', 'symbol', 'timeframe',
    'open', 'high', 'low', 'close', 'volume',
    'buy_volume', 'sell_volume', 'delta', 'cumulative_delta',
    'delta_high', 'delta_low', 'tick_count', 'is_gap', 'source',
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def tf_seconds(tf: str) -> int:
    if tf not in TF_SECONDS:
        raise ValueError(f'Timeframe desconocido: {tf}. '
                         f'Soportados: {list(TF_SECONDS)}')
    return TF_SECONDS[tf]


def period_start(ts: datetime, tf_secs: int) -> datetime:
    """Inicio del periodo que contiene a ts, alineado al reloj UTC."""
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    total = int((ts - epoch).total_seconds())
    start = (total // tf_secs) * tf_secs
    return datetime.fromtimestamp(start, tz=timezone.utc)


def parse_ts(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_vol(n: float) -> str:
    """Formato con puntos de miles sin decimales."""
    return f'{int(abs(n)):,}'.replace(',', '.')


# ── Clases de acumulacion ─────────────────────────────────────────────────────

class BarAccum:
    """Acumula ticks o barras de menor TF para construir una barra resampleada."""

    __slots__ = ('symbol', 'tf', 'tf_secs', 'pstart',
                 'open', 'high', 'low', 'close', 'volume',
                 'buy_volume', 'sell_volume',
                 'delta_high', 'delta_low', 'tick_count',
                 '_cum_delta_at_open')

    def __init__(self, symbol: str, tf: str, pstart: datetime,
                 cum_delta_at_open: float = 0.0) -> None:
        self.symbol    = symbol
        self.tf        = tf
        self.tf_secs   = tf_seconds(tf)
        self.pstart    = pstart
        self.open = self.high = self.low = self.close = None
        self.volume      = 0.0
        self.buy_volume  = 0.0
        self.sell_volume = 0.0
        self.delta_high  = 0.0
        self.delta_low   = 0.0
        self.tick_count  = 0
        self._cum_delta_at_open = cum_delta_at_open

    def add_tick(self, price: float, size: float, side: str) -> None:
        if self.open is None:
            self.open = price
            self.high = price
            self.low  = price
        else:
            self.high = max(self.high, price)
            self.low  = min(self.low,  price)
        self.close = price
        self.volume += size
        if side == 'buy':
            self.buy_volume += size
        elif side == 'sell':
            self.sell_volume += size
        d = self.buy_volume - self.sell_volume
        self.delta_high = max(self.delta_high, d)
        self.delta_low  = min(self.delta_low,  d)
        self.tick_count += 1

    def add_bar(self, row: dict) -> None:
        """Agrega una barra de menor TF (OHLCV)."""
        p_open  = float(row['open'])
        p_high  = float(row['high'])
        p_low   = float(row['low'])
        p_close = float(row['close'])
        vol     = float(row['volume'])
        bv      = float(row.get('buy_volume',  0) or 0)
        sv      = float(row.get('sell_volume', 0) or 0)
        dh      = float(row.get('delta_high',  0) or 0)
        dl      = float(row.get('delta_low',   0) or 0)
        tc      = int(row.get('tick_count', 1) or 1)

        if self.open is None:
            self.open = p_open
            self.high = p_high
            self.low  = p_low
        else:
            self.high = max(self.high, p_high)
            self.low  = min(self.low,  p_low)
        self.close = p_close
        self.volume      += vol
        self.buy_volume  += bv
        self.sell_volume += sv
        self.delta_high  = max(self.delta_high, dh)
        self.delta_low   = min(self.delta_low,  dl)
        self.tick_count  += tc

    def to_row(self, cum_delta: float, source_label: str) -> dict:
        if self.open is None:
            return {}   # barra vacia — no emitir
        delta = self.buy_volume - self.sell_volume
        ts    = self.pstart + timedelta(seconds=self.tf_secs)
        return {
            'timestamp':      ts.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'symbol':         self.symbol,
            'timeframe':      self.tf,
            'open':           self.open,
            'high':           self.high,
            'low':            self.low,
            'close':          self.close,
            'volume':         self.volume,
            'buy_volume':     self.buy_volume,
            'sell_volume':    self.sell_volume,
            'delta':          delta,
            'cumulative_delta': cum_delta,
            'delta_high':     self.delta_high,
            'delta_low':      self.delta_low,
            'tick_count':     self.tick_count,
            'is_gap':         'false',
            'source':         source_label,
        }


# ── Funciones de resample ─────────────────────────────────────────────────────

def resample_from_ticks(
    symbol:    str,
    date_str:  str,
    target_tf: str,
    data_dir:  Path,
) -> list[dict]:
    """
    Construye barras de target_tf desde ticks clasificados.
    Recupera order flow real (buy_vol, sell_vol, delta, cum_delta).
    """
    path = data_dir / 'ticks' / symbol / f'{date_str}.csv'
    if not path.exists():
        raise FileNotFoundError(f'Ticks no encontrados: {path}')

    tf_secs = tf_seconds(target_tf)
    rows: list[dict] = []
    cum_delta = 0.0
    current: Optional[BarAccum] = None

    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get('irregular', 'false').lower() == 'true':
                continue
            try:
                ts    = parse_ts(row['timestamp'])
                price = float(row['price'])
                size  = float(row['size'])
                side  = row.get('aggressor_side', 'unknown')
            except (ValueError, KeyError):
                continue
            if price <= 0 or size <= 0:
                continue

            pstart = period_start(ts, tf_secs)

            if current is None:
                current = BarAccum(symbol, target_tf, pstart, cum_delta)

            if pstart > current.pstart:
                # Cerramos la barra actual
                delta = current.buy_volume - current.sell_volume
                cum_delta += delta
                row_out = current.to_row(cum_delta, f'resampled_ticks→{target_tf}')
                if row_out:
                    rows.append(row_out)
                current = BarAccum(symbol, target_tf, pstart, cum_delta)

            current.add_tick(price, size, side)

    # Ultima barra
    if current and current.open is not None:
        delta = current.buy_volume - current.sell_volume
        cum_delta += delta
        row_out = current.to_row(cum_delta, f'resampled_ticks→{target_tf}')
        if row_out:
            rows.append(row_out)

    return rows


def resample_from_bars(
    symbol:    str,
    date_str:  str,
    source_tf: str,
    target_tf: str,
    data_dir:  Path,
) -> list[dict]:
    """
    Construye barras de target_tf desde barras de source_tf.
    El order flow se acumula si existe en el source, de lo contrario queda en 0.
    """
    path = data_dir / 'bars' / symbol / source_tf / f'{date_str}.csv'
    if not path.exists():
        raise FileNotFoundError(
            f'Barras {source_tf} no encontradas: {path}')

    src_secs    = tf_seconds(source_tf)
    target_secs = tf_seconds(target_tf)

    if src_secs >= target_secs:
        raise ValueError(
            f'source_tf ({source_tf}) debe ser menor que target_tf ({target_tf})')
    if target_secs % src_secs != 0:
        raise ValueError(
            f'{target_tf} no es divisible por {source_tf} '
            f'({target_secs} % {src_secs} = {target_secs % src_secs})')

    rows: list[dict] = []
    cum_delta = 0.0
    current: Optional[BarAccum] = None

    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get('is_gap', 'false').lower() == 'true':
                continue
            try:
                # El timestamp de una barra marca el CIERRE del periodo.
                # El inicio del periodo es timestamp - source_tf_secs.
                ts_close = parse_ts(row['timestamp'])
                ts_open  = ts_close - timedelta(seconds=src_secs)
            except (ValueError, KeyError):
                continue

            pstart = period_start(ts_open, target_secs)

            if current is None:
                current = BarAccum(symbol, target_tf, pstart, cum_delta)

            if pstart > current.pstart:
                delta = current.buy_volume - current.sell_volume
                cum_delta += delta
                row_out = current.to_row(cum_delta, f'resampled_{source_tf}→{target_tf}')
                if row_out:
                    rows.append(row_out)
                current = BarAccum(symbol, target_tf, pstart, cum_delta)

            current.add_bar(row)

    if current and current.open is not None:
        delta = current.buy_volume - current.sell_volume
        cum_delta += delta
        row_out = current.to_row(cum_delta, f'resampled_{source_tf}→{target_tf}')
        if row_out:
            rows.append(row_out)

    return rows


def write_bars(rows: list[dict], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=BAR_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)



def resample_file(
    source_path: Path,
    source_type: str,   # 'bars_TF' o 'ticks'
    target_tf:   str,
) -> dict[str, list[dict]]:
    """
    Resamplea un archivo CSV multi-dia a target_tf.
    Retorna un dict {date_str: [rows]} — una entrada por rueda.
    El cumulative_delta se reinicia en cada rueda.
    """
    if not source_path.exists():
        raise FileNotFoundError(f'Archivo no encontrado: {source_path}')

    tf_secs = tf_seconds(target_tf)

    # Detectar columnas del archivo fuente
    with open(source_path, encoding='utf-8-sig', newline='') as f:
        first_line = f.readline().strip()

    is_ticks = 'aggressor_side' in first_line or source_type == 'ticks'

    # Leer todas las filas
    with open(source_path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        all_rows = list(reader)

    # Agrupar por fecha (dia de mercado = fecha UTC del timestamp)
    from collections import defaultdict
    by_date: dict[str, list[dict]] = defaultdict(list)
    for row in all_rows:
        ts_raw = row.get('timestamp', '')
        if not ts_raw:
            continue
        try:
            ts = parse_ts(ts_raw)
        except Exception:
            continue
        date_key = ts.strftime('%Y-%m-%d')
        by_date[date_key].append(row)

    result: dict[str, list[dict]] = {}

    for date_str in sorted(by_date.keys()):
        day_rows = by_date[date_str]
        cum_delta = 0.0
        current: 'Optional[BarAccum]' = None
        out_rows: list[dict] = []

        # Detectar simbolo del primer row
        symbol = day_rows[0].get('symbol', 'UNKNOWN').upper()

        if is_ticks:
            src_label = f'resampled_ticks→{target_tf}'
            for row in day_rows:
                if row.get('irregular', 'false').lower() == 'true':
                    continue
                try:
                    ts    = parse_ts(row['timestamp'])
                    price = float(row['price'])
                    size  = float(row['size'])
                    side  = row.get('aggressor_side', 'unknown')
                except (ValueError, KeyError):
                    continue
                if price <= 0 or size <= 0:
                    continue
                pstart = period_start(ts, tf_secs)
                if current is None:
                    current = BarAccum(symbol, target_tf, pstart, cum_delta)
                if pstart > current.pstart:
                    delta = current.buy_volume - current.sell_volume
                    cum_delta += delta
                    r = current.to_row(cum_delta, src_label)
                    if r: out_rows.append(r)
                    current = BarAccum(symbol, target_tf, pstart, cum_delta)
                current.add_tick(price, size, side)
        else:
            # Detectar source_tf desde la columna 'timeframe' del primer row
            src_tf = day_rows[0].get('timeframe', source_type.replace('bars_',''))
            src_secs = tf_seconds(src_tf)
            if src_secs >= tf_secs:
                raise ValueError(
                    f'source ({src_tf}) debe ser menor que target ({target_tf})')
            src_label = f'resampled_{src_tf}→{target_tf}'
            for row in day_rows:
                if row.get('is_gap', 'false').lower() == 'true':
                    continue
                try:
                    ts_close = parse_ts(row['timestamp'])
                    ts_open  = ts_close - timedelta(seconds=src_secs)
                except (ValueError, KeyError):
                    continue
                pstart = period_start(ts_open, tf_secs)
                if current is None:
                    current = BarAccum(symbol, target_tf, pstart, cum_delta)
                if pstart > current.pstart:
                    delta = current.buy_volume - current.sell_volume
                    cum_delta += delta
                    r = current.to_row(cum_delta, src_label)
                    if r: out_rows.append(r)
                    current = BarAccum(symbol, target_tf, pstart, cum_delta)
                current.add_bar(row)

        # Ultima barra del dia
        if current and current.open is not None:
            delta = current.buy_volume - current.sell_volume
            cum_delta += delta
            r = current.to_row(cum_delta, src_label)
            if r: out_rows.append(r)

        if out_rows:
            result[date_str] = out_rows

    return result


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    p = argparse.ArgumentParser(
        description='Resample de barras OHLCV a timeframes mayores.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Modos de uso:

  Modo 1 — por fecha (comportamiento original):
    python scripts/resample_bars.py --symbol GGAL --date 2026-05-20 \\
        --source ticks --targets 5m 15m 1h

  Modo 2 — archivo multi-dia, un CSV por rueda:
    python scripts/resample_bars.py \\
        --file data/ticks/GGAL/historico.csv \\
        --source ticks --targets 5m 15m 1h \\
        --output per-day

  Modo 2 — archivo multi-dia, un solo CSV para todo el periodo:
    python scripts/resample_bars.py \\
        --file data/bars/GGAL/1m/historico.csv \\
        --source 1m --targets 5m 30m 1d \\
        --output single
        """,
    )
    # Modo 1: por simbolo/fecha
    p.add_argument('--symbol',   nargs='+',
                   help='Simbolo(s). Requerido en modo fecha.')
    p.add_argument('--date',     nargs='+',
                   help='YYYY-MM-DD. Puede ser multiple.')
    # Modo 2: archivo
    p.add_argument('--file',
                   help='Archivo CSV fuente multi-dia.')
    p.add_argument('--output', choices=['per-day', 'single'], default='per-day',
                   help='per-day: un CSV por rueda (default). '
                        'single: un CSV con todo el periodo.')
    # Comunes
    p.add_argument('--source',   required=True,
                   help='"ticks" o un TF fuente (1m, 5m, ...)')
    p.add_argument('--targets',  nargs='+', required=True,
                   help='TFs destino: 5m 15m 1h 1d 1w ...')
    p.add_argument('--data-dir', default='data')
    p.add_argument('--out-dir',
                   help='Directorio de salida para modo --file. '
                        'Default: data/bars/{symbol}/{tf}/')
    p.add_argument('--overwrite', action='store_true',
                   help='Sobreescribir archivos existentes.')
    args = p.parse_args()

    data_dir   = Path(args.data_dir)
    use_ticks  = args.source.lower() == 'ticks'
    file_mode  = args.file is not None

    # Validaciones
    if not file_mode and (not args.symbol or not args.date):
        p.error('Sin --file, se requieren --symbol y --date.')

    if not use_ticks:
        src_secs = tf_seconds(args.source)
        for tgt in args.targets:
            if tf_seconds(tgt) <= src_secs:
                p.error(f'source ({args.source}) debe ser menor que target ({tgt})')
            if tf_seconds(tgt) % src_secs != 0:
                p.error(f'{tgt} no es divisible por {args.source}')

    total_written = 0

    # ── Modo archivo multi-dia ─────────────────────────────────────────────
    if file_mode:
        src_path = Path(args.file)
        # Intentar detectar simbolo desde el path
        symbol_guess = src_path.parent.parent.name.upper()

        for target_tf in args.targets:
            print(f'\n  Resampleando {src_path.name} → {target_tf} '
                  f'(output={args.output})')
            try:
                by_day = resample_file(src_path, args.source, target_tf)
            except (FileNotFoundError, ValueError) as e:
                print(f'  ERROR: {e}')
                continue

            if not by_day:
                print(f'  VACIO: sin datos en {src_path}')
                continue

            # Directorio de salida
            symbol = list(by_day.values())[0][0].get('symbol', symbol_guess)
            out_base = Path(args.out_dir) if args.out_dir \
                       else data_dir / 'bars' / symbol / target_tf

            if args.output == 'per-day':
                for date_str, rows in sorted(by_day.items()):
                    out_path = out_base / f'{date_str}.csv'
                    if out_path.exists() and not args.overwrite:
                        print(f'    SKIP  {date_str} (ya existe)')
                        continue
                    write_bars(rows, out_path)
                    total_written += 1
                    vols = [float(r['volume']) for r in rows]
                    print(f'    OK    {date_str}  {len(rows)} barras  '
                          f'vol={fmt_vol(sum(vols))}  → {out_path}')

            else:  # single
                all_rows = []
                for date_str in sorted(by_day.keys()):
                    all_rows.extend(by_day[date_str])
                dates = sorted(by_day.keys())
                fname = f'{dates[0]}__{dates[-1]}_{target_tf}.csv'
                out_path = out_base / fname
                if out_path.exists() and not args.overwrite:
                    print(f'    SKIP {out_path} (ya existe)')
                else:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    write_bars(all_rows, out_path)
                    total_written += 1
                    vols = [float(r['volume']) for r in all_rows]
                    print(f'    OK  {len(all_rows)} barras en {len(dates)} ruedas  '
                          f'vol={fmt_vol(sum(vols))}  → {out_path}')

    # ── Modo fecha ─────────────────────────────────────────────────────────
    else:
        for symbol in args.symbol:
            for date_str in args.date:
                for target_tf in args.targets:
                    out_path = (data_dir / 'bars' / symbol
                                / target_tf / f'{date_str}.csv')
                    if out_path.exists() and not args.overwrite:
                        print(f'  SKIP  {symbol}/{target_tf}/{date_str}')
                        continue
                    try:
                        if use_ticks:
                            rows = resample_from_ticks(
                                symbol, date_str, target_tf, data_dir)
                            src_label = 'ticks'
                        else:
                            rows = resample_from_bars(
                                symbol, date_str, args.source,
                                target_tf, data_dir)
                            src_label = args.source
                        if not rows:
                            print(f'  VACIO {symbol}/{target_tf}/{date_str}')
                            continue
                        write_bars(rows, out_path)
                        total_written += 1
                        vols = [float(r['volume']) for r in rows]
                        deltas = [float(r['delta']) for r in rows]
                        print(f'  OK    {symbol}/{target_tf}/{date_str}  '
                              f'{len(rows)} barras  '
                              f'vol={fmt_vol(sum(vols))}  '
                              f'delta={fmt_vol(sum(deltas))}  '
                              f'[{src_label}→{target_tf}]  → {out_path}')
                    except (FileNotFoundError, ValueError) as e:
                        print(f'  ERROR {symbol}/{target_tf}/{date_str}: {e}')

    print(f'\n  {total_written} archivo(s) generado(s).')


if __name__ == '__main__':
    main()
    
