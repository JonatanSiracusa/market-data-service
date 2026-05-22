# Market Data Service (MDS)

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white"/>
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white"/>
  <img src="https://img.shields.io/badge/WebSocket-live-010101?style=flat-square&logo=socketdotio&logoColor=white"/>
  <img src="https://img.shields.io/badge/Windows-DDE-0078D6?style=flat-square&logo=windows&logoColor=white"/>
  <img src="https://img.shields.io/badge/tests-384_passed-brightgreen?style=flat-square"/>
  <img src="https://img.shields.io/badge/coverage-84%25-green?style=flat-square"/>
  <img src="https://img.shields.io/badge/status-production-brightgreen?style=flat-square"/>
</p>

**Tick-by-tick order flow for the Argentine equity market.**  
Every trade classified as buyer or seller-initiated. Full footprint analytics. Divergence detection. Real-time dashboard. Served live over WebSocket.

![MDS terminal output](docs/images/terminal.png)

---

## The problem

Market data platforms deliver ticks and OHLCV bars. That is where they stop.

Aggressor side — who initiated each trade — is either absent or requires expensive specialized feeds. Order flow metrics (delta, cumulative delta, buy/sell volume split) don't exist as a first-class output anywhere at the retail level. Footprint charts require dedicated platforms that don't expose their data programmatically. Volume Profile requires post-processing from raw data that most platforms don't persist. Historical replay — running a recorded session through the same live pipeline — is simply not a concept that exists in any retail platform.

The result: raw ticks arrive, and everything beyond price and volume has to be built from scratch, differently, for every project that needs it.

**MDS solves this at the source.** It takes raw OHLCV ticks captured in real time — currently from e-trader (DDE), with ThinkOrSwim and NinjaTrader on the roadmap — and converts them into a rich, standardized output:

- **Aggressor classification** via Lee-Ready on every tick
- **Multi-timeframe bars** with full order flow: `buy_volume`, `sell_volume`, `delta`, `cumulative_delta`, `delta_high`, `delta_low`
- **Footprint** — volume by price level, POC, stacked imbalances, absorption zones, unfinished auctions
- **Volume Profile** — POC, Value Area (70%), HVN, LVN. Post-session PNG export with dark-theme chart
- **Divergence alerts** — regular and hidden, detected automatically
- **Historical tick persistence** — every classified tick saved to CSV, replayable through the identical live pipeline
- **Standard WebSocket and REST API** — ready to consume from any language, any downstream system

Every project in the stack — regime detection models, risk systems, execution algorithms, research notebooks — consumes the same contract regardless of which platform the original ticks came from.

---

## What it does

| | Feature | Detail |
|--|---------|--------|
| 🔴 | **Tick ingestion** | DDE polling at 100ms, incremental volume from e-trader's accumulated field, exponential backoff reconnection |
| 🧠 | **Lee-Ready classification** | `price >= ask → buy(quote)`, `price <= bid → sell(quote)`, mid-price → tick rule. Confidence level on every trade. Zero-spread handled gracefully |
| 📊 | **Multi-timeframe bars** | 1m, 5m, 15m, 30m, 1h, 1d simultaneously. Clock-aligned. Gap-fill for illiquid instruments |
| ⚡ | **Order flow** | `buy_volume`, `sell_volume`, `delta`, `cumulative_delta`, `delta_high`, `delta_low` per bar. Session reset at open |
| 🦶 | **Footprint analytics** | Volume by price level with buy/sell split. POC, stacked imbalances, absorption zones, unfinished auctions, delta efficiency |
| 📉 | **Divergence detection** | Regular and hidden divergences between price and cumulative delta. Rolling window, session-aware |
| 📈 | **Volume Profile** | Built from classified ticks (fallback: footprint → bars). Auto tick-size, POC/VAH/VAL highlighted. PNG export |
| 💻 | **Terminal console** | Color-coded live monitor: green/red ticks, cyan bar boxes, magenta footprint boxes, yellow-background divergence alerts |
| 🖥️ | **Browser dashboard** | 12 draggable panels with persistent layout. Candlestick, delta, cum-delta, footprint heatmap, delta profile, tape, bubble chart, order flow, session stats, multi-symbol, alert log |
| 🔁 | **Paper money replay** | Replay any recorded session at configurable speed (1×, 2×, 5×, 10×, instant). Pause/resume controls in dashboard. Full WebSocket mode |
| 💾 | **Persistence** | Classified ticks, bars, order flow, and footprint to daily CSV. Append-only, date-rotating, flush-on-shutdown |
| ✅ | **Classification audit** | Post-session CLI verifies Lee-Ready accuracy: mismatch rate, bid/ask coverage, confidence distribution |
| 🔀 | **Bar resampling** | Generate any higher timeframe (up to 1w) from ticks or lower-TF bars. Recovers real order flow when sourced from ticks. Per-day or single-file output for multi-day periods |

---

## Live output

### Terminal console

```
$ python scripts/console.py --symbol GGAL --tf 1m

  [TICK] GGAL  price=6235.00  size=76.095  bid=6230.0  ask=6235.0  aggressor=buy(quote)   14:02:01
  [TICK] GGAL  price=6225.00  size=30.000  bid=6225.0  ask=6235.0  aggressor=sell(quote)  14:02:04

-- GGAL  1m  14:02:00  ─────────────────────────────────────────────────────
  O=6235.00  H=6250.00  L=6220.00  C=6240.00  vol=850.000  ticks=142
  buy=62%  sell=38%  ▲ +204.000  cum +204.000
  delta_high=218.000  delta_low=-12.000  is_gap=False
─────────────────────────────────────────────────────────────────────────────

-- FP  GGAL  1m  14:02:00  ────────────────────────────────────────────────
  8 price levels  POC=6235.00  delta_efficiency=+0.24
  stacked_imbalances=2  absorption_levels=1  unfinished_auction=False
─────────────────────────────────────────────────────────────────────────────

 >> DIV   REGULAR BEARISH  GGAL/5m  14:15 -- price +2.50 but cum_delta -180.000
```

### Volume Profile (post-session)

![Volume Profile](docs/images/volume_profile.png)

```
$ python scripts/volume_profile.py --symbol GGAL --date 2026-05-19 --tf 5m --plot
```

---

## Architecture

![MDS Architecture](docs/images/architecture.png)

```
e-trader (DDE)         CSV replay
     |                     |
     v                     |
 DDEBridge (100ms)    CSVReplaySource
 Windows thread  -->  asyncio.Queue
                            |
                            v
                      TickRouter
                   +------+------+
              TickFilter    AggressorClassifier
                              (Lee-Ready)
                   +------+------+
                   v      v      v
              BarBuilder FootprintBuilder DeltaTracker *
              (per tf)   (per tf)
                   |
           +-------+-------+
           v               v
       BarCache        CSV Writers
    (ring buffer)    ticks | bars | footprint | orderflow
           |
           v
     WebSocket Manager --> Browser Dashboard
     REST API             Terminal Console
                          Any WS consumer
```

> `*` DeltaTracker updates **after** all builders. This guarantees `sum(bar deltas) == cumulative_delta` across all timeframes simultaneously at every bar boundary.

---

## Dashboard

12 panels, all draggable and resizable. Layout persists across sessions via localStorage.

| Panel | What it shows | Key insight |
|-------|--------------|-------------|
| **Candlestick + Volume** | OHLCV with buy/sell volume coloring | Divergence arrows overlaid from the alert engine |
| **Delta per bar** | Buy vol − Sell vol histogram | Confirms or contradicts price direction per bar |
| **Cumulative Delta** | Session-cumulated delta line | Dynamic color (green/red). Classic divergence signal. Y-axis in nominal format |
| **Footprint heatmap** | Volume by price level, buy/sell split, column headers | POC marker, buy/sell/delta columns with nominal format and sign |
| **Delta Profile** | Horizontal delta histogram for last bar | Where buyers/sellers were most aggressive |
| **Tape / Time & Sales** | Real-time tick stream with nominal sizes | Green = buy aggressor, red = sell. Large prints visible immediately |
| **Bubble Chart** | Each tick as a bubble (size = volume) | Cluster analysis of aggressor activity by price level |
| **Order Flow** | Buy/sell vol, delta, cum delta, bar chart | Quick dominance read without interpreting charts |
| **Session Stats + VP** | VWAP, range, volume, bars, gaps, cum delta | Button to generate and download Volume Profile PNG |
| **Multi-symbol** | Last price, delta, cum delta per symbol | Monitor multiple instruments simultaneously |
| **Alert Log** | Divergences, stacked imbalances, absorption, unfinished auctions | Timestamped, auto-detected, color-coded |
| **Replay controls** | Pause / 1× 2× 5× 10× max speed | Only visible in Paper Money mode |

---

## API

### WebSocket -- `ws://host:8001/ws`

```json
{"action": "subscribe", "symbol": "GGAL", "tf": "5m",
 "types": ["bar", "orderflow", "footprint", "divergence"]}

{
  "v": "1", "type": "bar", "symbol": "GGAL", "tf": "5m",
  "ts": "2026-05-20T17:05:00+00:00",
  "open": 6235.0, "high": 6280.0, "low": 6220.0, "close": 6265.0,
  "volume": 1250000.0, "buy_volume": 780000.0, "sell_volume": 470000.0,
  "delta": 310000.0, "cumulative_delta": 1450000.0,
  "delta_high": 340000.0, "delta_low": -50000.0,
  "tick_count": 142, "is_gap": false
}

{
  "type": "divergence", "symbol": "GGAL", "timeframe": "5m",
  "div_type": "regular", "direction": "bearish",
  "timestamp": "2026-05-20T17:15:00+00:00",
  "detail": "price +2.50 but cum_delta -180000 -- weakening rally"
}
```

### REST -- `http://host:8001`

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/health` | Service and source status |
| `GET` | `/metrics` | Ticks/sec, bars/min, active WS clients |
| `GET` | `/config` | Active configuration + replay mode flag |
| `GET` | `/bars/{symbol}/{tf}/latest` | Last closed bar |
| `GET` | `/bars/{symbol}/{tf}/last/{n}` | Last N bars (max 1000) |
| `GET` | `/bars/{symbol}/{tf}/before/{date}` | Historical context via yfinance |
| `GET` | `/vp/{symbol}/{tf}?date=YYYY-MM-DD` | Generate and download Volume Profile PNG |
| `POST` | `/subscriptions` | Add symbol/timeframe without restart |
| `GET` | `/replay/status` | Replay state: active, speed, paused |
| `POST` | `/replay/speed/{value}` | Change replay speed at runtime |
| `POST` | `/replay/pause` | Pause replay |
| `POST` | `/replay/resume` | Resume replay |

---

## Quickstart

```bash
git clone https://github.com/JonatanSiracusa/market-data-service.git
cd market-data-service

pip install -r requirements.txt
pip install pywin32 yfinance matplotlib colorama websockets

# Verify DDE (Windows only)
python -c "import win32ui; import dde; print('DDE OK')"
```

Configure `config/symbols.yaml` — add as many symbols as needed:

```yaml
symbols:
  - symbol:     GGAL
    plazo:      "24hs"
    tick_size:  0.01
    timeframes: [1m, 5m, 15m, 30m]

  - symbol:     YPFD
    plazo:      "24hs"
    tick_size:  0.01
    timeframes: [1m, 5m, 15m, 30m]
```

```bash
# 1. Open e-trader and wait for prices to update.

# 2. Start MDS (market hours 11:00-17:00 ART)
python scripts/start.py

# 3. Open dashboard
#    http://localhost:8001/

# 4. Terminal monitor (second terminal)
python scripts/console.py --symbol GGAL --tf 1m

# 5. After session: Volume Profile + classification audit + resample
python scripts/volume_profile.py --symbol GGAL --date $(date +%Y-%m-%d) --tf 5m --plot
python scripts/verify_aggressor.py --date $(date +%Y-%m-%d) --symbol GGAL
python scripts/resample_bars.py --symbol GGAL --date $(date +%Y-%m-%d) --source ticks --targets 3m 15m 1h 1d

# Run tests (no e-trader required)
python -m pytest tests/ -q
```

### Daily workflow

```
10:55  Open e-trader. Verify prices are updating.
10:58  python scripts/start.py
11:00  Market opens. Verify badge shows "En vivo · e-trader"
       http://localhost:8001/ in browser
       Second terminal: python scripts/console.py --symbol GGAL --tf 1m
17:00  Ctrl+C. Data saved automatically to data/
17:05  python scripts/volume_profile.py --symbol GGAL --date TODAY --tf 5m --plot
       python scripts/verify_aggressor.py --date TODAY --symbol GGAL
       python scripts/resample_bars.py --symbol GGAL --date TODAY --source ticks --targets 3m 15m 1h 1d
```

---

## Data layout

```
data/
├── ticks/GGAL/2026-05-20.csv          # classified tick stream (source for VP and replay)
├── bars/GGAL/1m/2026-05-20.csv        # OHLCV + full order flow per timeframe
├── bars/GGAL/5m/2026-05-20.csv        # resampled from ticks — source=resampled_ticks→5m
├── orderflow/GGAL/1m/2026-05-20.csv   # order flow metrics per bar
├── footprint/GGAL/5m/2026-05-20.csv   # volume by price level (fallback for VP)
└── vp/GGAL/vp_2026-05-20_5m.png       # Volume Profile PNG (generated post-session)
```

All CSV files are append-only, date-rotating at midnight UTC. The tick CSV is the primary source for both Volume Profile and Paper Money replay. The `source` column in every bar CSV identifies its origin: `etrade_ar` (live), `resampled_ticks→5m` (resampled from ticks), or `yfinance` (historical warm-up, no order flow).

---

## Tech stack

| Tool | Purpose |
|------|---------|
| `Python 3.11` | Core language |
| `FastAPI` + `uvicorn` | WebSocket + REST server, static dashboard |
| `pywin32` | DDE connection to e-trader (Windows only) |
| `asyncio` + `threading` | Async/sync bridge for DDE polling |
| `yfinance` | Historical bars for warm-up (prior sessions only — no delayed intraday data) |
| `pandas` + `numpy` | CSV processing, Volume Profile computation |
| `matplotlib` | Volume Profile dark-theme PNG export (Agg backend, thread-safe) |
| `colorama` | ANSI color output for terminal console |
| `websockets` | WebSocket client for terminal console |
| `lightweight-charts` | TradingView charting library (browser) |
| `pytest` + `pytest-asyncio` | 384 tests, 84% coverage |

---

## Engineering decisions

**DDE polling at 100ms, emit only on `ltu` change** — pywin32 exposes `Request` (polling) but not `StartAdvise` (push). Active polling at 100ms gives ~10 reads/second. The bridge emits a tick only when e-trader's `ltu` field (last-trade timestamp) changes, ensuring each emitted tick corresponds to a real execution. The tick timestamp uses the system clock at poll time rather than `ltu` (which has 1-second resolution), giving ~100ms precision.

**Incremental volume with baseline initialization** — e-trader exposes cumulative daily volume (`voln`). On the first poll, the system establishes a baseline without emitting a tick. This avoids the "giant first tick" problem where connecting mid-session would produce a single tick with the entire morning's volume, corrupting the first bar's delta and order flow metrics.

**yfinance warm-up truncated to prior session** — yfinance delivers MERV data with 15–20 minutes of delay for intraday timeframes. The warm-up loads historical context only up to midnight UTC (prior session close) for timeframes below 4h. The current session's bars are built exclusively from live DDE ticks, avoiding stale or gapped candles at chart startup.

**AggressorClassifier preserves pre-classified ticks** — when replaying recorded sessions, ticks carry `aggressor_side` from the original live run. The classifier passes them through unchanged, ensuring replay results are identical to the original live session.

**DeltaTracker after BarBuilder** — at a period boundary, the triggering tick belongs to the new period but `cumulative_delta` hasn't been updated yet. Updating the tracker after all builders keeps `sum(bar deltas) == cumulative_delta` exact across all timeframes simultaneously.

**BarClock disabled in replay** — the BarClock generates heartbeats based on wall clock time. During replay, `now >= period_end` is always true — every heartbeat would close a bar. In replay mode the BarClock is disabled; bars close from tick timestamps via `BarBuilder.update()`.

**Volume Profile from ticks, not footprint** — the VP is built from the classified tick CSV with auto-computed tick size, giving full flexibility to choose granularity post-session. Footprint and bar CSVs serve as fallbacks. The tick-based VP also inherits the full buy/sell classification, producing accurate buy/sell histograms per price level.

**Bar resampling recovers order flow from ticks** — when resampling from a tick CSV, `resample_bars.py` accumulates `buy_volume` and `sell_volume` per bar from the classified `aggressor_side` field. This means a 15m bar resampled from ticks has the same order flow quality as a 15m bar captured live. Resampling from bar CSVs propagates whatever order flow the source had; resampling from yfinance bars produces zeros.

**CSV over database in v1** — MERV has at most 20 liquid instruments. At 1m bars that is ~360 rows/symbol/day. No server to install, files are directly readable, and they double as the replay source. Database migration planned for v2 without API contract changes.

---

## Roadmap

- **L2 market depth** — 5-level order book via Matriz DMA WebSocket
- **ThinkOrSwim source** — extend to US markets via Charles Schwab API
- **NinjaTrader source** — additional data source adapter
- **Analytics layer** — VWAP bands, Market Profile, Naked POC tracking
- **Volume Profile as dashboard panel** — interactive, not just PNG download
- **Database backend** — DuckDB or TimescaleDB for v2
- **Docker** — containerized deployment

---

## Project structure

```
src/
├── contracts.py                 # EnrichedTick, OHLCVBar, FootprintBar (public contract)
├── config.py
├── core/
│   ├── tick_router.py           # Central tick dispatcher
│   ├── aggressor_classifier.py  # Lee-Ready + zero-spread handling
│   ├── bar_builder.py           # OHLCV aggregation per (symbol, tf)
│   ├── footprint_builder.py     # Volume-by-price-level aggregation
│   ├── delta_tracker.py         # Cumulative delta (updates after builders)
│   ├── divergence_detector.py   # Regular and hidden divergence detection
│   ├── bar_cache.py             # Ring buffer per (symbol, timeframe)
│   ├── bar_clock.py             # Heartbeat for gap-fill (disabled in replay)
│   └── book_manager.py          # Bid/ask state
├── sources/
│   ├── etrader_ar.py            # e-trader DDE source — 100ms polling, incremental voln, baseline init
│   ├── dde_bridge.py            # Windows thread <-> asyncio queue bridge, ltu-based emit
│   ├── csv_replay.py            # CSV replay with pause/resume/speed control
│   ├── yfinance_source.py       # Historical bars (prior sessions only for short TF)
│   └── factory.py
├── api/
│   ├── main.py                  # FastAPI app, lifespan, replay endpoints
│   ├── ws_manager.py            # WebSocket pub/sub per (symbol, tf, type)
│   ├── rest_router.py           # REST endpoints including VP generation
│   └── ws_protocol.py           # Message parsing and validation
├── persistence/
│   ├── tick_writer.py
│   ├── bar_writer.py
│   ├── footprint_writer.py
│   └── orderflow_writer.py
└── dashboard/
    └── index.html               # Browser dashboard (served at GET /)

├── scripts/
│   ├── start.py                     # Production launcher
│   ├── replay.py                    # Paper money replay with WS mode
│   ├── console.py                   # Color terminal monitor
│   ├── volume_profile.py            # Post-session VP analysis and PNG export
│   ├── verify_aggressor.py          # Lee-Ready classification audit
│   ├── resample_bars.py             # Resample to any higher TF (1m→1w). Supports ticks as source for real order flow
│   └── test_etrade.py               # Live DDE verification
```

---

## Documentation

| Document | Contents |
|----------|----------|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Pipeline design, ADRs, tick-to-output data flow |
| [`docs/API_REFERENCE.md`](docs/API_REFERENCE.md) | Complete WebSocket + REST + CSV field reference |
| [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) | Setup, testing, adding symbols and sources |
| [`MDS_Dashboard_Guia.docx`](docs/MDS_Dashboard_Guia.docx) | User guide: all panels explained with trading implications |

---

## Related projects

This service is the real-time data layer for a broader quantitative trading infrastructure:

- [Quantitative Market Regimes](https://github.com/JonatanSiracusa/quantitative-market-regimes) — HMM-based regime detection consuming MDS bars
- [Market Risk — VaR & GARCH](https://github.com/JonatanSiracusa/market-risk-var-garch)
- [Options Expiration Analysis](https://github.com/JonatanSiracusa/options-expiration-analysis)

---

## Status

🟢 **Production** — live during MERV trading hours (11:00–17:00 ART). Full pipeline verified with real ticks: DDE connection at 100ms, Lee-Ready classification with zero mismatch rate on production data, multi-timeframe bars, footprint analytics, divergence detection, WebSocket streaming to browser dashboard and terminal console. Volume Profile and classification audit run post-session daily.

---

## Author

**Jonatan Siracusa**  
[LinkedIn](https://www.linkedin.com/in/ajsiracusa) · [GitHub](https://github.com/JonatanSiracusa) · [Medium](https://jonatansiracusa.medium.com)