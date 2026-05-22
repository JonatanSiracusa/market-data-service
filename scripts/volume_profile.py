"""
Volume Profile desde los datos del MDS.

Fuentes soportadas (en orden de precision):
  1. Ticks clasificados  — data/ticks/SYMBOL/YYYY-MM-DD.csv       (mas preciso)
  2. Footprint CSV       — data/footprint/SYMBOL/TF/YYYY-MM-DD.csv
  3. Barras OHLCV        — data/bars/SYMBOL/TF/YYYY-MM-DD.csv      (menos preciso)

Requiere:
    pip install pandas matplotlib

Como correrlo:
    python scripts/volume_profile.py --symbol GGAL --date 2026-05-18
    python scripts/volume_profile.py --symbol GGAL --date 2026-05-18 --tf 5m --plot
    python scripts/volume_profile.py --symbol GGAL --date 2026-05-18 --tick-size 5 --plot
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


# ── Tipos ─────────────────────────────────────────────────────────────────────

@dataclass
class VolumeProfileLevel:
    price:       float
    volume:      float     # volumen total (buy + sell)
    buy_volume:  float
    sell_volume: float

    @property
    def delta(self) -> float:
        return self.buy_volume - self.sell_volume

    @property
    def buy_pct(self) -> float:
        return self.buy_volume / self.volume * 100 if self.volume > 0 else 0.0

    @property
    def sell_pct(self) -> float:
        return self.sell_volume / self.volume * 100 if self.volume > 0 else 0.0


@dataclass
class VolumeProfile:
    symbol:     str
    period:     str              # descripcion del periodo (fecha o rango)
    tick_size:  float
    levels:     list[VolumeProfileLevel]
    tf:         str = ''         # timeframe usado (ej: '1m', '5m')
    session:    str = ''         # horario de la sesion (ej: '11:00-17:00 ART')

    # Metricas derivadas
    poc:        VolumeProfileLevel = None   # Point of Control
    va_high:    float = 0.0                 # Value Area High
    va_low:     float = 0.0                 # Value Area Low
    total_volume: float = 0.0

    def __post_init__(self):
        if not self.levels:
            return
        self.total_volume = sum(lvl.volume for lvl in self.levels)
        self.poc          = max(self.levels, key=lambda l: l.volume)
        self.va_high, self.va_low = self._calc_value_area()

    def _calc_value_area(self) -> tuple[float, float]:
        """
        Calcula el Value Area: el rango de precios que contiene el 70%
        del volumen total. Metodo clasico: expandir desde el POC hacia
        arriba y hacia abajo, tomando el lado con mas volumen en cada paso.
        """
        if not self.levels or self.total_volume == 0:
            return 0.0, 0.0

        target    = self.total_volume * 0.70
        sorted_by_price = sorted(self.levels, key=lambda l: l.price)
        poc_idx   = sorted_by_price.index(self.poc)

        accumulated = self.poc.volume
        lo_idx = poc_idx
        hi_idx = poc_idx

        while accumulated < target:
            can_go_up   = hi_idx + 1 < len(sorted_by_price)
            can_go_down = lo_idx - 1 >= 0

            if not can_go_up and not can_go_down:
                break

            vol_up   = sorted_by_price[hi_idx + 1].volume if can_go_up   else -1
            vol_down = sorted_by_price[lo_idx - 1].volume if can_go_down else -1

            if vol_up >= vol_down:
                hi_idx     += 1
                accumulated += sorted_by_price[hi_idx].volume
            else:
                lo_idx     -= 1
                accumulated += sorted_by_price[lo_idx].volume

        return (
            sorted_by_price[hi_idx].price,
            sorted_by_price[lo_idx].price,
        )

    def hvn(self, threshold_pct: float = 1.5) -> list[VolumeProfileLevel]:
        """
        High Volume Nodes: niveles con volumen mayor a threshold_pct
        veces el promedio. Son zonas donde el precio desacelera.
        """
        if not self.levels:
            return []
        avg = self.total_volume / len(self.levels)
        return [l for l in self.levels if l.volume > avg * threshold_pct]

    def lvn(self, threshold_pct: float = 0.5) -> list[VolumeProfileLevel]:
        """
        Low Volume Nodes: niveles con volumen menor a threshold_pct
        veces el promedio. Son zonas donde el precio se mueve rapido.
        """
        if not self.levels:
            return []
        avg = self.total_volume / len(self.levels)
        return [l for l in self.levels if l.volume < avg * threshold_pct]

    def print_summary(self) -> None:
        print(f'\n{"=" * 55}')
        print(f'  Volume Profile — {self.symbol}  {self.period}')
        print(f'{"=" * 55}')
        if self.poc:
            print(f'  POC       : {self.poc.price:.2f}  '
                  f'({self.poc.volume:>12.0f} nominal)')
        print(f'  VA High   : {self.va_high:.2f}')
        print(f'  VA Low    : {self.va_low:.2f}')
        print(f'  Vol total : {self.total_volume:>12.0f}')
        print(f'  Niveles   : {len(self.levels)}')

        hvns = self.hvn()
        lvns = self.lvn()
        print(f'  HVN       : {len(hvns)} niveles '
              f'({[f"{h.price:.2f}" for h in sorted(hvns, key=lambda x: x.volume, reverse=True)[:3]]})')
        print(f'  LVN       : {len(lvns)} niveles '
              f'({[f"{l.price:.2f}" for l in sorted(lvns, key=lambda x: x.price)[:3]]})')

    def print_profile(self, bar_width: int = 40) -> None:
        """
        Imprime el Volume Profile con formato rico en consola.
        Buy en verde, sell en rojo. POC, VAH y VAL marcados.
        """
        if not self.levels:
            return

        try:
            from colorama import Fore, Style, init as colorama_init
            colorama_init(autoreset=True)
            G = Fore.GREEN + Style.BRIGHT
            R = Fore.RED   + Style.BRIGHT
            Y = Fore.YELLOW + Style.BRIGHT
            C = Fore.CYAN
            D = Fore.WHITE + Style.DIM
            B = Style.BRIGHT
            E = Style.RESET_ALL
        except ImportError:
            G = R = Y = C = D = B = E = ''

        max_vol    = max(l.volume for l in self.levels)
        sorted_lvl = sorted(self.levels, key=lambda l: l.price, reverse=True)

        # Calcular columnas
        price_w = 8
        vol_w   = 10
        total_w = price_w + 2 + vol_w + 2 + 6 + 2 + bar_width + 12

        print()
        print(f'{C}  Volume Profile — {self.symbol}  {self.period}{E}')
        print(f'{D}  {"─" * (total_w - 2)}{E}')
        sep_line = f'  {"─" * total_w}'

        for lvl in sorted_lvl:
            # Barras buy/sell proporcionales al maximo de la sesion
            buy_len  = round(lvl.buy_volume  / max_vol * bar_width) if max_vol else 0
            sell_len = round(lvl.sell_volume / max_vol * bar_width) if max_vol else 0
            # Aseguramos que al menos 1 caracter si hay volumen
            if lvl.buy_volume  > 0 and buy_len  == 0: buy_len  = 1
            if lvl.sell_volume > 0 and sell_len == 0: sell_len = 1

            buy_bar  = f'{G}{"█" * buy_len}{E}'
            sell_bar = f'{R}{"█" * sell_len}{E}'
            bar      = buy_bar + sell_bar

            # Tags
            is_poc = self.poc and abs(lvl.price - self.poc.price) < 1e-6
            is_vah = self.va_high and abs(lvl.price - self.va_high) < 1e-6
            is_val = self.va_low  and abs(lvl.price - self.va_low)  < 1e-6

            if is_poc:
                price_str = f'{Y}{B}{lvl.price:{price_w}.2f}{E}'
                tag = f'  {Y}← POC  {self._fmt_vol(lvl.volume)}{E}'
            elif is_vah:
                price_str = f'{C}{lvl.price:{price_w}.2f}{E}'
                tag = f'  {C}← VAH{E}'
            elif is_val:
                price_str = f'{C}{lvl.price:{price_w}.2f}{E}'
                tag = f'  {C}← VAL{E}'
            else:
                price_str = f'{D}{lvl.price:{price_w}.2f}{E}'
                tag = ''

            vol_str = f'{D}{self._fmt_vol(lvl.volume):>{vol_w}}{E}'
            pct_str = f'{G}{lvl.buy_pct:5.1f}%{E}'

            print(f'  {price_str}  {vol_str}  {pct_str}  {bar}{tag}')

        print(f'{D}  {"─" * (total_w - 2)}{E}')
        self.print_summary()

    @staticmethod
    def _fmt_vol(n: float) -> str:
        if abs(n) >= 1_000_000: return f"{n/1_000_000:.2f}M"
        if abs(n) >= 1_000:     return f"{n/1_000:.1f}k"
        return f"{n:.0f}"


# ── Construccion del perfil ───────────────────────────────────────────────────


def _auto_level_size(median_price: float, target_levels: int = 50) -> float:
    """
    Calcula el tamaño de nivel automatico para agrupar ticks en el VP.
    Apunta a ~target_levels niveles para un rango tipico del 4% del precio.
    """
    import math
    if median_price <= 0:
        return 1.0
    magnitude = 10 ** math.floor(math.log10(median_price))
    candidates = [magnitude * f for f in (0.001, 0.002, 0.005, 0.01,
                                          0.02,  0.05,  0.1,  0.2, 0.5, 1.0)]
    typical_range = median_price * 0.04  # rango esperado del 4% del precio
    best = candidates[5]
    best_diff = float('inf')
    for step in candidates:
        n = typical_range / step
        diff = abs(n - target_levels)
        if diff < best_diff:
            best_diff = diff
            best = step
    return best


def build_from_ticks_csv(
    symbol:    str,
    date_str:  str,
    data_dir:  Path,
    tick_size: float | None = None,
) -> 'VolumeProfile':
    """
    Construye el Volume Profile desde el CSV de ticks clasificados.
    tick_size=None: se calcula automaticamente desde el precio mediano.
    """
    try:
        import pandas as pd
    except ImportError:
        raise ImportError('pip install pandas')

    path = data_dir / 'ticks' / symbol / f'{date_str}.csv'
    if not path.exists():
        raise FileNotFoundError(f'No encontrado: {path}')

    # Intentar leer con header, si falla asumir sin header
    try:
        df = pd.read_csv(path, encoding='utf-8-sig',
                         on_bad_lines='skip', low_memory=False)
        # Verificar que las columnas esperadas existen
        if 'price' not in df.columns or 'size' not in df.columns:
            raise ValueError('Sin columnas price/size')
    except Exception:
        # Fallback: leer sin header asignando nombres por posicion
        COLS = ['timestamp','symbol','price','size',
                'bid_price','bid_size','ask_price','ask_size',
                'aggressor_side','aggressor_confidence',
                'source','conditions','irregular']
        df = pd.read_csv(path, encoding='utf-8-sig', header=None,
                         names=COLS[:13], on_bad_lines='skip', low_memory=False)

    # Filtrar irregulares
    if 'irregular' in df.columns:
        df = df[df['irregular'].astype(str).str.lower() != 'true']

    df['price'] = pd.to_numeric(df['price'], errors='coerce')
    df['size']  = pd.to_numeric(df['size'],  errors='coerce')
    df = df.dropna(subset=['price', 'size'])
    df = df[(df['price'] > 0) & (df['size'] > 0)]

    if df.empty:
        raise ValueError(f'Sin ticks validos en {path}')

    # Filtrar precios anomalos usando el IQR
    q1 = df['price'].quantile(0.05)
    q3 = df['price'].quantile(0.95)
    df = df[(df['price'] >= q1 * 0.9) & (df['price'] <= q3 * 1.1)]

    if df.empty:
        raise ValueError(f'Sin ticks validos despues de filtrar en {path}')

    # Tick_size automatico desde el precio mediano
    if tick_size is None or tick_size <= 0:
        tick_size = _auto_level_size(float(df['price'].median()))

    df['level'] = (df['price'] / tick_size).round() * tick_size
    df['level'] = df['level'].round(8)

    if 'aggressor_side' in df.columns:
        df['buy_vol']  = df['size'].where(df['aggressor_side'] == 'buy',  0.0)
        df['sell_vol'] = df['size'].where(df['aggressor_side'] == 'sell', 0.0)
    else:
        df['buy_vol']  = df['size'] * 0.5   # sin clasificacion: 50/50
        df['sell_vol'] = df['size'] * 0.5

    agg = df.groupby('level').agg(
        volume   =('size',     'sum'),
        buy_vol  =('buy_vol',  'sum'),
        sell_vol =('sell_vol', 'sum'),
    ).reset_index()

    levels = [
        VolumeProfileLevel(
            price       = float(row['level']),
            volume      = float(row['volume']),
            buy_volume  = float(row['buy_vol']),
            sell_volume = float(row['sell_vol']),
        )
        for _, row in agg.iterrows()
    ]

    # Calcular horario de la sesion desde los timestamps del CSV (hora local)
    session_str = ''
    try:
        if 'timestamp' in df.columns:
            from datetime import datetime as _dt
            ts = pd.to_datetime(df['timestamp'], utc=True, errors='coerce').dropna()
            if len(ts):
                # Convertimos a hora local usando datetime de Python (funciona en Windows)
                t_start_utc = ts.min().to_pydatetime()
                t_end_utc   = ts.max().to_pydatetime()
                t_start_loc = t_start_utc.astimezone()
                t_end_loc   = t_end_utc.astimezone()

                # strftime('%Z') en Windows retorna el nombre completo en el
                # idioma del sistema ("Hora estandar de Argentina").
                # Usamos el offset UTC para deducir la abreviatura correcta.
                _OFFSET_TO_TZ = {
                    '-0300': 'ART', '-0200': 'BRST', '-0500': 'PET',
                    '+0000': 'UTC', '+0100': 'CET',  '+0200': 'EET',
                    '-0400': 'CLT', '-0600': 'CST',  '+0300': 'MSK',
                }
                offset_str = t_start_loc.strftime('%z')   # ej: '-0300'
                tz_abbr = _OFFSET_TO_TZ.get(offset_str, offset_str or 'local')

                session_str = (t_start_loc.strftime('%H:%M') + '-'
                               + t_end_loc.strftime('%H:%M') + ' ' + tz_abbr)
    except Exception:
        pass

    return VolumeProfile(
        symbol    = symbol,
        period    = date_str,
        levels    = levels,
        tick_size = tick_size,
        session   = session_str,
    )


def build_from_footprint_csv(
    symbol:    str,
    date_str:  str,
    tf:        str,
    data_dir:  Path,
    tick_size: float = 0.01,
) -> VolumeProfile:
    """
    Construye el Volume Profile desde el CSV de footprint del MDS.
    data/footprint/SYMBOL/TF/YYYY-MM-DD.csv

    Este es el metodo mas preciso porque el footprint tiene el volumen
    exacto por nivel de precio con separacion buy/sell.
    """
    import pandas as pd

    path = data_dir / 'footprint' / symbol / tf / f'{date_str}.csv'
    if not path.exists():
        raise FileNotFoundError(
            f'No se encontro footprint: {path}\n'
            f'Asegurate de que el MDS guardo datos para ese dia.'
        )

    df = pd.read_csv(path)

    # Acumulamos volumen por nivel de precio a lo largo de todas las barras.
    agg: dict[float, dict] = {}

    for _, row in df.iterrows():
        price    = round(float(row['price']) / tick_size) * tick_size
        buy_vol  = float(row.get('buy_volume',  row.get('buy_vol',  0)))
        sell_vol = float(row.get('sell_volume', row.get('sell_vol', 0)))

        if price not in agg:
            agg[price] = {'buy': 0.0, 'sell': 0.0}
        agg[price]['buy']  += buy_vol
        agg[price]['sell'] += sell_vol

    levels = [
        VolumeProfileLevel(
            price=price,
            volume=v['buy'] + v['sell'],
            buy_volume=v['buy'],
            sell_volume=v['sell'],
        )
        for price, v in agg.items()
    ]
    levels.sort(key=lambda l: l.price)

    return VolumeProfile(
        symbol=symbol,
        period=f'{date_str} {tf}',
        tick_size=tick_size,
        levels=levels,
    )


def build_from_bars_csv(
    symbol:    str,
    date_str:  str,
    tf:        str,
    data_dir:  Path,
    tick_size: float = 0.01,
) -> VolumeProfile:
    """
    Construye una aproximacion del Volume Profile desde las barras OHLCV.
    data/bars/SYMBOL/TF/YYYY-MM-DD.csv

    Como las barras no tienen el volumen por precio, distribuimos el
    volumen uniformemente entre high y low de cada barra (aproximacion
    menos precisa que el footprint, pero util cuando no hay footprint).
    """
    import pandas as pd
    import numpy as np

    path = data_dir / 'bars' / symbol / tf / f'{date_str}.csv'
    if not path.exists():
        raise FileNotFoundError(f'No se encontro el CSV de barras: {path}')

    df = pd.read_csv(path, parse_dates=['timestamp'])
    df = df[~df['is_gap']]   # sin barras de gap

    agg: dict[float, dict] = {}

    for _, row in df.iterrows():
        low    = float(row['low'])
        high   = float(row['high'])
        volume = float(row['volume'])
        buy_v  = float(row.get('buy_volume',  volume / 2))
        sell_v = float(row.get('sell_volume', volume / 2))

        # Niveles de precio dentro del rango de la barra.
        low_r  = round(low  / tick_size) * tick_size
        high_r = round(high / tick_size) * tick_size
        prices = np.arange(low_r, high_r + tick_size / 2, tick_size)
        prices = [round(p / tick_size) * tick_size for p in prices]

        if not prices:
            prices = [round((low + high) / 2 / tick_size) * tick_size]

        n       = len(prices)
        vol_per = volume / n
        buy_per = buy_v  / n
        sel_per = sell_v / n

        for price in prices:
            if price not in agg:
                agg[price] = {'buy': 0.0, 'sell': 0.0}
            agg[price]['buy']  += buy_per
            agg[price]['sell'] += sel_per

    levels = [
        VolumeProfileLevel(
            price=price,
            volume=v['buy'] + v['sell'],
            buy_volume=v['buy'],
            sell_volume=v['sell'],
        )
        for price, v in agg.items()
    ]
    levels.sort(key=lambda l: l.price)

    return VolumeProfile(
        symbol=symbol,
        period=f'{date_str} {tf} (desde barras)',
        tick_size=tick_size,
        levels=levels,
    )


def build_multi_day(
    symbol:     str,
    dates:      list[str],
    tf:         str,
    data_dir:   Path,
    tick_size:  float = 0.01,
    use_footprint: bool = True,
) -> VolumeProfile:
    """
    Construye el Volume Profile acumulado de multiples dias.
    Util para ver el perfil semanal, mensual, etc.
    """
    all_levels: dict[float, dict] = {}

    for date_str in dates:
        try:
            if use_footprint:
                vp = build_from_footprint_csv(symbol, date_str, tf, data_dir, tick_size)
            else:
                vp = build_from_bars_csv(symbol, date_str, tf, data_dir, tick_size)

            for lvl in vp.levels:
                if lvl.price not in all_levels:
                    all_levels[lvl.price] = {'buy': 0.0, 'sell': 0.0}
                all_levels[lvl.price]['buy']  += lvl.buy_volume
                all_levels[lvl.price]['sell'] += lvl.sell_volume

        except FileNotFoundError as e:
            print(f'  [SKIP] {date_str}: {e}')

    levels = [
        VolumeProfileLevel(
            price=price,
            volume=v['buy'] + v['sell'],
            buy_volume=v['buy'],
            sell_volume=v['sell'],
        )
        for price, v in all_levels.items()
    ]
    levels.sort(key=lambda l: l.price)

    period = f'{dates[0]} → {dates[-1]}' if len(dates) > 1 else dates[0]
    return VolumeProfile(
        symbol=symbol,
        period=period,
        tick_size=tick_size,
        levels=levels,
    )


# ── Grafico con matplotlib ────────────────────────────────────────────────────

def _auto_tick_size(prices: list[float]) -> float:
    """
    Calcula el step del eje Y automaticamente.
    Apunta a mostrar entre 10 y 30 labels en el rango real de precios.
    """
    if not prices:
        return 1.0
    import math
    rng = max(prices) - min(prices)
    if rng <= 0:
        return 1.0
    # Calculamos el step para tener ~15 divisiones en el rango
    raw_step = rng / 15.0
    # Redondeamos al numero redondo mas cercano (1, 2, 5, 10, 20, 50, ...)
    magnitude = 10 ** math.floor(math.log10(raw_step))
    factors = [1.0, 2.0, 5.0, 10.0]
    best = magnitude * factors[-1]
    best_diff = float('inf')
    for f in factors:
        step = magnitude * f
        diff = abs(rng / step - 15)
        if diff < best_diff:
            best_diff = diff
            best = step
    return best


def plot_profile(vp: VolumeProfile, save_path: Path | None = None, show: bool = True) -> None:
    """
    Volume Profile con matplotlib — dark theme.
    Titulo centrado, ejes etiquetados, leyenda, pie con stats completos.
    """
    try:
        import matplotlib
        matplotlib.use('Agg')   # backend no-interactivo, seguro en threads
        import matplotlib.pyplot as plt
        import matplotlib.patches as mpatches
        import matplotlib.ticker as ticker
        from datetime import datetime
    except ImportError:
        print('matplotlib no instalado: pip install matplotlib')
        return

    if not vp.levels:
        print('Sin niveles para graficar.')
        return

    matplotlib.rcParams['font.family'] = ['monospace', 'Consolas', 'DejaVu Sans Mono']

    # ── Colores ───────────────────────────────────────────────────────────────
    BG    = '#0d1117'; BG2   = '#161b22'; GREEN  = '#3fb950'
    RED   = '#f85149'; POC_C = '#ff9500'; VA_C   = '#8b949e'
    TEXT  = '#e6edf3'; MUTED = '#8b949e'; GRID   = '#21262d'

    sorted_lvl = sorted(vp.levels, key=lambda l: l.price)
    prices     = [l.price for l in sorted_lvl]
    n          = len(prices)
    if n == 0: return

    # Filtrar niveles con precio anomalo (price=0 o muy alejado del IQR).
    # Ocurre cuando hay ticks con price=0 en el CSV de origen.
    import statistics
    median_p = statistics.median(prices)
    threshold_low  = median_p * 0.5
    threshold_high = median_p * 2.0
    sorted_lvl = [l for l in sorted_lvl
                  if threshold_low < l.price < threshold_high]
    if not sorted_lvl:
        print('Sin niveles validos despues de filtrar anomalos.')
        return
    prices = [l.price for l in sorted_lvl]
    n      = len(prices)

    row_h  = max(0.22, min(0.50, 12.0 / n))
    fig_h  = max(7, n * row_h + 3.5)
    fig, ax = plt.subplots(figsize=(14, fig_h))
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)

    # ── Barras ────────────────────────────────────────────────────────────────
    # Altura de barra: espaciado real entre niveles x 0.85
    if n >= 2:
        spacings = sorted([sorted_lvl[i+1].price - sorted_lvl[i].price
                           for i in range(n-1) if sorted_lvl[i+1].price > sorted_lvl[i].price])
        bar_h = spacings[len(spacings)//2] * 0.85
    else:
        bar_h = vp.tick_size * 0.85

    max_vol = max(l.volume for l in vp.levels) or 1

    for lvl in sorted_lvl:
        is_poc = vp.poc and abs(lvl.price - vp.poc.price) < 1e-6
        if is_poc:
            ax.barh(lvl.price, max_vol * 1.12, height=bar_h * 1.4,
                    color=POC_C, alpha=0.07, align='center', zorder=0)
        ax.barh(lvl.price, lvl.buy_volume, height=bar_h,
                color=GREEN, alpha=0.85, align='center', linewidth=0)
        ax.barh(lvl.price, lvl.sell_volume, height=bar_h,
                left=lvl.buy_volume, color=RED, alpha=0.85,
                align='center', linewidth=0)

    # ── Lineas de referencia ──────────────────────────────────────────────────
    if vp.poc:
        ax.axhline(y=vp.poc.price, color=POC_C, linewidth=1.4,
                   linestyle='--', zorder=4, alpha=0.9, label=f'POC {vp.poc.price:.2f}')
    if vp.va_high:
        ax.axhline(y=vp.va_high, color=VA_C, linewidth=0.8,
                   linestyle=(0,(4,4)), zorder=4, alpha=0.8,
                   label=f'VAH {vp.va_high:.2f}')
    if vp.va_low:
        ax.axhline(y=vp.va_low, color=VA_C, linewidth=0.8,
                   linestyle=(0,(4,4)), zorder=4, alpha=0.8,
                   label=f'VAL {vp.va_low:.2f}')

    # ── Anotaciones ───────────────────────────────────────────────────────────
    right_x = max_vol * 1.04
    def ann(price, label, color):
        ax.annotate(label, xy=(right_x, price), fontsize=10,
                    color=color, weight='bold', va='center')
    if vp.poc:   ann(vp.poc.price,  f'← POC', POC_C)
    if vp.va_high: ann(vp.va_high, f'← VAH', VA_C)
    if vp.va_low:  ann(vp.va_low,  f'← VAL', VA_C)

    # ── Eje Y: tick_size automatico, labels cada 2 intervalos ────────────────
    y_step = _auto_tick_size(prices)
    p_min  = min(prices)
    p_max  = max(prices)
    y_min  = (p_min // y_step - 1) * y_step
    y_max  = (p_max // y_step + 2) * y_step
    ax.set_ylim(y_min, y_max)
    ax.yaxis.set_major_locator(ticker.MultipleLocator(y_step * 2))
    ax.yaxis.set_minor_locator(ticker.MultipleLocator(y_step))
    ax.set_ylabel('Precio', color=MUTED, fontsize=12)

    # Agregar ticks extra para POC, VAH y VAL si no caen en un tick regular.
    # Coloreamos sus labels: POC en naranja, VAH y VAL en cyan.
    special = {}   # price -> color
    if vp.poc:    special[vp.poc.price] = (POC_C, 'bold')
    if vp.va_high and vp.va_high not in special:
        special[vp.va_high] = ('#58d4f5', 'normal')
    if vp.va_low  and vp.va_low  not in special:
        special[vp.va_low]  = ('#58d4f5', 'normal')

    # Ticks regulares + precios especiales
    import numpy as np
    regular = list(np.arange(y_min, y_max + y_step, y_step * 2))
    all_ticks = sorted(set(regular) | set(special.keys()))
    ax.set_yticks(all_ticks)

    # Formatter: sin decimales
    def ytick_fmt(x, _):
        return f'{x:.0f}'
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(ytick_fmt))

    # Colorear cada tick label
    fig.canvas.draw()
    for lbl in ax.yaxis.get_majorticklabels():
        try:
            v = float(lbl.get_text().replace(',', '').replace('−', '-'))
        except ValueError:
            continue
        matched = next(
            ((c, w) for p, (c, w) in special.items() if abs(v - p) < 0.01),
            None,
        )
        if matched:
            lbl.set_color(matched[0])
            lbl.set_fontweight(matched[1])
            lbl.set_fontsize(9.5)
        else:
            lbl.set_color(MUTED)

    # ── Eje X: formato en miles (100k) ────────────────────────────────────────
    def human_k(x, _):
        if abs(x) >= 1e6: return f'{x/1e6:.1f}M'
        if abs(x) >= 1e3: return f'{x/1e3:.0f}k'
        return f'{x:.0f}'
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(human_k))
    ax.set_xlabel('Volumen nominal', color=MUTED, fontsize=12)

    # ── Estilos ───────────────────────────────────────────────────────────────
    for spine in ax.spines.values(): spine.set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=10, which='both')
    ax.grid(axis='x', color=GRID, linewidth=0.5, alpha=0.6)
    ax.grid(axis='y', color=GRID, linewidth=0.3, alpha=0.3, which='minor')
    ax.set_axisbelow(True)

    # ── Titulo centrado ───────────────────────────────────────────────────────
    total_vol  = sum(l.volume for l in vp.levels)
    buy_total  = sum(l.buy_volume  for l in vp.levels)
    sell_total = sum(l.sell_volume for l in vp.levels)

    def fmv(n):
        """Formato legible sin decimales para miles."""
        if abs(n) >= 1e9: return f'{n/1e9:.1f}B'
        if abs(n) >= 1e6: return f'{n/1e6:.1f}M'
        if abs(n) >= 1e3: return str(int(n/1e3)) + 'k'
        return str(int(n))

    # Horario local de la sesion
    try:
        tz_name = datetime.now().astimezone().tzname() or 'local'
    except Exception:
        tz_name = 'local'

    # Titulo en una sola linea centrada
    tf_label      = ('  ' + vp.tf) if getattr(vp, 'tf', '') else ''
    session_label = getattr(vp, 'session', '') or tz_name
    title = ('Volume Profile - ' + vp.symbol + '  ' + vp.period + tf_label
             + '  |  Session: ' + session_label
             + '  |  Total Vol: ' + fmv(total_vol))
    ax.set_title(title, color=TEXT, fontsize=14, pad=8, loc='center')

    # ── Leyenda ───────────────────────────────────────────────────────────────
    buy_p  = mpatches.Patch(color=GREEN, label='Buy aggressor',  alpha=0.85)
    sell_p = mpatches.Patch(color=RED,   label='Sell aggressor', alpha=0.85)
    poc_p  = mpatches.Patch(color=POC_C, label='POC',  fill=False,
                             linewidth=1.4, linestyle='--')
    va_p   = mpatches.Patch(color=VA_C,  label='Value Area',  fill=False,
                             linewidth=0.8, linestyle=(0,(4,4)))
    ax.legend(handles=[buy_p, sell_p, poc_p, va_p],
              facecolor=BG2, edgecolor=GRID, labelcolor=MUTED,
              fontsize=11, loc='upper right')

    # ── Pie: stats ────────────────────────────────────────────────────────────
    # HVN y LVN
    if n >= 3:
        mean_vol = total_vol / n
        hvn = [f'{l.price:.2f}' for l in sorted_lvl if l.volume >= mean_vol * 1.5]
        lvn = [f'{l.price:.2f}' for l in sorted_lvl if l.volume <= mean_vol * 0.4]
    else:
        hvn, lvn = [], []

    def fp(v): return str(int(v)) if v == int(v) else f'{v:.2f}'
    poc_str  = ('POC=' + fp(vp.poc.price))   if vp.poc     else 'POC=—'
    vah_str  = ('VAH=' + fp(vp.va_high))     if vp.va_high else 'VAH=—'
    val_str  = ('VAL=' + fp(vp.va_low))      if vp.va_low  else 'VAL=—'
    hvn_str  = ('HVN=' + ','.join(fp(float(p)) for p in hvn[:5])) if hvn else 'HVN=—'
    lvn_str  = ('LVN=' + ','.join(fp(float(p)) for p in lvn[:5])) if lvn else 'LVN=—'
    va_pct   = getattr(vp, 'va_pct', 70)

    footer = (f'Value Area: {va_pct}%  |  {poc_str}  |  '
              f'{vah_str}  |  {val_str}  |  {hvn_str}  |  {lvn_str}')
    fig.text(0.5, 0.01, footer, ha='center', va='bottom',
             color=MUTED, fontsize=8,
             fontfamily='monospace')

    plt.tight_layout(pad=1.5, rect=[0, 0.03, 1, 1])

    if save_path:
        plt.savefig(save_path, dpi=150, bbox_inches='tight', facecolor=BG)
        print(f'  Grafico guardado en: {save_path}')
    if show:
        plt.show()
    plt.close()


# ── Script standalone ─────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description='Volume Profile desde datos del MDS')
    p.add_argument('--symbol',    required=True,  help='Ticker. Ej: GGAL')
    p.add_argument('--date',      required=True,
                   help='Fecha o rango. Ej: 2024-01-15  o  2024-01-15:2024-01-19')
    p.add_argument('--tf',        default='5m',   help='Timeframe del footprint')
    p.add_argument('--tick-size', type=float, default=0.01)
    p.add_argument('--data-dir',  default='data/')
    p.add_argument('--plot',      action='store_true', help='Mostrar grafico en pantalla')
    p.add_argument('--save-plot', default=None,
                   help='Ruta de salida del PNG. '
                        'Default: data/vp/{symbol}/vp_{date}_{tf}.png')
    p.add_argument('--from-bars', action='store_true',
                   help='Usar barras OHLCV en lugar de footprint (menos preciso)')
    return p.parse_args()


def main() -> None:
    args     = parse_args()
    data_dir = Path(args.data_dir)

    # Rango de fechas: --date 2024-01-15 o --date 2024-01-15:2024-01-19
    if ':' in args.date:
        from datetime import date, timedelta
        start_str, end_str = args.date.split(':')
        start = date.fromisoformat(start_str)
        end   = date.fromisoformat(end_str)
        dates = []
        d = start
        while d <= end:
            dates.append(d.isoformat())
            d += timedelta(days=1)
    else:
        dates = [args.date]

    print(f'\n  Construyendo Volume Profile para {args.symbol}...')
    print(f'  Fechas   : {dates[0]}{"  →  " + dates[-1] if len(dates) > 1 else ""}')
    print(f'  Timeframe: {args.tf}')
    print(f'  Fuente   : {"barras OHLCV (aprox.)" if args.from_bars else "footprint (preciso)"}')

    if len(dates) == 1:
        try:
            if not args.from_bars:
                vp = build_from_footprint_csv(
                    args.symbol, dates[0], args.tf, data_dir, args.tick_size,
                )
            else:
                vp = build_from_bars_csv(
                    args.symbol, dates[0], args.tf, data_dir, args.tick_size,
                )
        except FileNotFoundError as e:
            print(f'\n  ERROR: {e}')
            print(f'  Intentando con --from-bars...')
            vp = build_from_bars_csv(
                args.symbol, dates[0], args.tf, data_dir, args.tick_size,
            )
    else:
        vp = build_multi_day(
            args.symbol, dates, args.tf, data_dir, args.tick_size,
            use_footprint=not args.from_bars,
        )

    vp.print_summary()
    vp.print_profile()

    if args.plot or args.save_plot:
        # Construimos el path de guardado si no fue especificado.
        if args.save_plot:
            save = Path(args.save_plot)
        else:
            # Convencion: data/vp/{symbol}/vp_{date}_{tf}.png
            date_label = dates[0] if len(dates) == 1 else f'{dates[0]}_{dates[-1]}'
            vp_dir = data_dir / 'vp' / args.symbol.upper()
            vp_dir.mkdir(parents=True, exist_ok=True)
            save = vp_dir / f'vp_{date_label}_{args.tf}.png'

        plot_profile(vp, save_path=save, show=args.plot)


if __name__ == '__main__':
    main()
    
