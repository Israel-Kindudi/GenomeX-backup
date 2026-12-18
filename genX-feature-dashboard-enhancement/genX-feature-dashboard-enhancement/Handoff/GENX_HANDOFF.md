# 🧬 GenX / SYNTHX Project — Complete Context Handoff

**Purpose of this document:** Resume the GenX project in a new chat without losing depth. Save this as `GENX_CONTEXT.md` in the repo root.

---

## 1. 🎯 Project Overview

**GenX (SYNTHX)** is a quantitative trading framework that models markets as a chromosome-like data structure called **Market DNA**. It extracts 8 statistical chromosomes from price data, optimises strategy parameters using a genetic algorithm, and runs live trading on MetaTrader 5 with adaptive risk management, regime detection, ML filtering, and a real-time web terminal.

**Our dual role in this project:**
- **Chief Executive System & Intelligence Researcher** (strategic decisions)
- **Full-stack engineer + quant researcher** (implementation)

**Core capabilities:**
- Market DNA extraction (volatility, momentum, volume, correlation, fractal, regime, efficiency, stability)
- 10+ trading strategies (scalping & trend)
- Fast backtester with pre-computed indicators
- Genetic algorithm optimisation guided by DNA
- Live trading engine with MT5 integration
- Breakeven + profit lock stop management
- Multi-terminal support
- Real-time terminal monitor (Rich TUI)
- Streamlit dashboard
- Data mining pipeline (regime detection, win prediction, surrogate models)
- Audit suite (single-file integrity + quality tool)
- Full-stack web platform (Next.js + FastAPI)

---

## 2. 🗂️ GenX Project Structure (Trading System)

```
genX/                                (main quant project — Python)
├── config.py                        # ASSETS, TIMEFRAMES, paths
├── requirements.txt
├── runtime.txt
├── .streamlit/config.toml
│
├── data/                            # Raw CSV price data
├── dna_results/                     # Market DNA JSON profiles
├── research_data/                   # trades.jsonl, insights.json, versions
├── optimization_results/            # GA summaries
├── optimized_strategies/            # Best parameters per strategy/symbol
├── genetic_optimization/            # GA intermediate results
├── backtest_reports/                # Individual backtest reports
├── backtest_optimized_results/      # Optimized backtests
├── live_results/                    # Session logs (trades.json, events.jsonl, performance.json)
├── validation_results/
├── surrogate_models/                # Trained surrogate models for GA
├── trade_models/per_symbol/         # ML win/loss predictors
├── mining_results/                  # Data mining outputs (versioned)
├── audit_outputs/                   # Audit suite outputs
│
├── strategies/
│   ├── __init__.py
│   ├── base.py
│   ├── scalping.py
│   ├── scalping_rsi_vwma.py
│   ├── scalping_dmi_macd.py
│   ├── scalping_bb_macd_tm.py
│   ├── scalping_hma_stoch.py
│   ├── scalping_vwap_stochrsi.py
│   ├── trend_following.py
│   ├── trend_following_adx.py
│   ├── trend_vwma_sott.py
│   ├── trend_pmax_nsm.py
│   └── trend_aroon_rsi_sma.py
│
├── backtester/
│   ├── __init__.py
│   ├── engine.py
│   ├── fast_engine.py
│   └── metrics.py
│
├── dna/
│   ├── __init__.py
│   ├── analyzer.py
│   └── context.py
│
├── research/
│   ├── __init__.py
│   └── database.py
│
├── optimization/
│   ├── __init__.py
│   ├── genetic.py
│   ├── strategy_optimizer.py
│   ├── optimization_runner.py
│   └── run_batch_optimization.py
│
├── analysis/
│   ├── strategy_grouping.py
│   ├── strategy_affinity_validation.py
│   └── dataset_overview.py
│
├── validation/
│   ├── validator.py
│   ├── live_validator.py
│   └── report_generator.py
│
├── live_trading/
│   ├── __init__.py
│   ├── live_regime_detection.py     # MAIN live engine (with regime + ML filter)
│   ├── live_multi_terminal.py
│   ├── ml_filter.py
│   └── live_comparison.py
│
├── dashboard/
│   ├── __init__.py
│   └── app.py                       # Streamlit dashboard
│
├── mining/
│   ├── __init__.py
│   ├── feature_engineering.py       # Vectorized + Rich terminal
│   ├── regime_detector.py           # Offline K-Means
│   ├── regime_detector_live.py      # Live per-cycle detection
│   ├── predictive_modeling.py       # Win predictor (RF)
│   ├── strategy_regime_analysis.py  # Strategy × Regime matrix
│   ├── pipeline.py                  # Orchestrator with live dashboard
│   ├── ml_surrogate.py              # Surrogate model for GA
│   ├── trade_predictor.py           # Per-symbol predictor
│   ├── per_symbol_predictor.py      # Batch training
│   ├── shap_explainer.py            # SHAP explanations
│   └── analyze_live_sessions.py
│
├── utils/
│   ├── helpers.py
│   ├── interactive_config.py
│   └── live_config_interactive.json
│
├── feature/
│   ├── run_live.py
│   ├── run_live_optimized.py
│   └── run_live_reg_detection.py    # CLI with regime + ML filter flags
│
├── backtest/
│   ├── backtest_optimized.py
│   └── import_reports_to_db.py      # Bridge with Rich dashboard
│
├── scripts/
│   ├── check_readiness.py
│   ├── test_feature_engineering.py
│   └── compare_filtered_vs_unfiltered.py
│
├── mt5_connection.py                # Multi-terminal MT5 connector
├── monitor.py                       # Real-time Rich terminal monitor
├── audit_suite.py                   # Single-file audit (L0 + L1)
├── backtest_runner.py
├── aggregate_summaries.py
├── run_missing_optimization.py
└── README.md
```

---

## 3. 🎯 Key Parameters & Configuration

### `config.py`

```python
ASSETS = [
    # Synthetic indices (Weltrade broker)
    'BreakX 600', 'BreakX 1200', 'BreakX 1800',
    'FX Vol 20', 'FX Vol 40', 'FX Vol 60', 'FX Vol 80', 'FX Vol 99',
    'PainX 600', 'GainX 800',
    'FiboX', 'FlipX 1', 'FlipX 2', 'FlipX 3', 'FlipX 4',
    'PlusX 1', 'TrendX 600', 'TrendX 1200',
    'GainX 400', 'GainX 600', 'GainX 999',

    # Forex pairs (broker uses _i suffix)
    'EURUSD', 'GBPUSD', 'USDJPY', 'USDCHF', 'AUDUSD',
    'NZDUSD', 'USDCAD', 'EURGBP', 'EURJPY', 'GBPJPY',
    'AUDJPY', 'EURAUD', 'EURCHF', 'GBPCHF',
    'XAUUSD', 'XAGUSD',
]

TIMEFRAMES = ['1m', '5m', '15m', '30m', '1h', '4h']
INITIAL_CAPITAL = 10000
RISK_PER_TRADE = 1.0

ALL_SYMBOLS = ASSETS   # alias
```

### MT5 Broker — Weltrade

- Symbol mapping for Forex uses `_i` suffix (e.g., `EURUSD_i`, `EURJPY_i`, `XAUUSD_i`)
- The `GENX_TO_MT5_MAP` dict in `mt5_connection.py` handles this translation
- Synthetic indices use their names directly

### `utils/live_config_interactive.json`

```json
{
  "symbols": ["BreakX 600", "BreakX 1200", "BreakX 1800"],
  "strategies": ["Scalping DMI+MACD (default)", "Trend Following (default)"],
  "demo": true,
  "cycles": 1000,
  "interval": 16,
  "risk": 2,
  "terminal": null,
  "max_positions": 7,
  "max_per_strategy": 3,
  "use_optimized": true,
  "breakeven_trigger": 0.4,
  "profit_lock_fraction": 0.5,
  "use_regime_detection": true,
  "use_ml_filter": false,
  "ml_threshold": 0.55
}
```

---

## 4. 🧬 Strategy Catalogue (Complete)

| Strategy Class | Registered Name | Category | Best Timeframes |
|:---------------|:----------------|:---------|:----------------|
| `ScalpingStrategy` | `Scalping (default)` | Scalping | M1–M15 |
| `ScalpingStrategyRSI_VWMA` | `Scalping RSI+VWMA (default)/(tuned)` | Scalping | M5, M15 |
| `ScalpingStrategyDMI_MACD` | `Scalping DMI+MACD (default)/(tuned)` | Scalping | M5, M30 |
| `ScalpingStrategyBB_MACD_TM` | `Scalping BB+MACD+TM (default)/(tuned)` | Scalping | M5, M15 |
| `ScalpingStrategyHMA_Stoch` | `Scalping HMA+Stoch (default)/(tuned)` | Scalping | M1, M5 |
| `ScalpingStrategyVWAP_StochRSI` | `Scalping VWAP+StochRSI (default)` | Scalping | M5, M15 |
| `TrendFollowingStrategy` | `Trend Following (default)` | Trend | H1, H4 |
| `TrendFollowingADX` | `Trend Following ADX (default)` | Trend | H1, H4 |
| `TrendStrategyVWMA_SOTT` | `Trend VWMA+SOTT (default)/(tuned)` | Trend | H1, H4 |
| `TrendStrategyPMax_NSM` | `Trend PMax+NSM (default)/(tuned)` | Trend | H1, H4 |
| `TrendStrategyAroonRSI_SMA` | `Trend Aroon+RSI+SMA (default)/(tuned)` | Trend | H1, H4 |

**Signal contract:** every strategy returns:

```python
{
    'action': 'BUY' | 'SELL' | 'CLOSE_LONG' | 'CLOSE_SHORT' | 'HOLD',
    'entry': float,             # required for BUY/SELL
    'stop_loss': float,         # required for BUY/SELL
    'take_profit': float,       # required for BUY/SELL
    'confidence': float,        # optional 0–100
    'signal_reason': str,       # optional explanation
}
```

**Full documentation** exists at `strategies/STRATEGIES_DOCUMENTATION.md`.

---

## 5. 🚀 Complete Command Reference

### Setup
```bash
git clone https://github.com/Israel-Kindudi/genX.git
cd genX
py -3.12 -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

### DNA Extraction
```bash
python dna/analyzer.py
```

### Backtesting
```bash
python backtest_runner.py
python backtest/backtest_optimized.py
```

### Optimisation
```bash
python optimization/run_batch_optimization.py
```

### Bridge — Backtest Reports → Research DB
```bash
python backtest/import_reports_to_db.py
```

### Audit Suite (L0 + L1)
```bash
python audit_suite.py run-all
python audit_suite.py verify-live --sample 500000
python audit_suite.py sync
python audit_suite.py check-quality
python audit_suite.py version
python audit_suite.py --no-dashboard run-all
```

### Mining Pipeline
```bash
python mining/pipeline.py
python mining/per_symbol_predictor.py
python scripts/check_readiness.py
python analysis/dataset_overview.py
```

### Live Engine
```bash
# Interactive config
python feature/run_live_reg_detection.py

# With saved config
python feature/run_live_reg_detection.py -c utils/live_config_interactive.json

# With ML filter
python feature/run_live_reg_detection.py -c utils/live_config_interactive.json --use-ml-filter --ml-threshold 0.55

# With multi-terminal
python feature/run_live_reg_detection.py -c utils/live_config_interactive.json --terminal "C:\Program Files\Weltrade MT5 Terminal\Terminal64.exe"
```

### Monitor
```bash
python monitor.py
python monitor.py --interval 2
```

### Streamlit Dashboard
```bash
streamlit run dashboard/app.py
```

---

## 6. 🐛 Bugs Solved (Chronological)

1. ✅ **`order_send` returned None / Invalid "comment"** — fixed by forcing comment to `"GenX"` in the connector.
2. ✅ **MT5 unsupported filling mode (10030)** — added dynamic detection + fallback (FOK → IOC → RETURN).
3. ✅ **`TRADE_RETCODE_UNSUPPORTED_FILLING_MODE` AttributeError** — replaced with numeric constant `10030`.
4. ✅ **Position count drift (local vs MT5)** — added periodic reconciliation every 10 cycles + history-based PnL recovery.
5. ✅ **Stale trades losing PnL** — kept them in DB with `status='stale'`, recovered from MT5 history when possible.
6. ✅ **MT5Connection `__new__` rejected `terminal_path`** — removed singleton pattern entirely.
7. ✅ **`ALL_SYMBOLS` vs `ASSETS`** — added alias in `config.py`.
8. ✅ **DNAAnalyzer missing args** — instantiated per-symbol inside the engine.
9. ✅ **Bridge importing millions of backtest trades slowly (3+ hours)** — replaced O(n²) loop with O(1) indexed lookup (5000× speedup).
10. ✅ **BOS-style breakeven** — changed from SL-distance-based to TP-distance-based, with profit lock fraction.
11. ✅ **Optimized params not found** — scan-based file matching (ignores spaces, parens, etc.).
12. ✅ **Win rate & PnL metrics zero in Overview** — computed from live sessions + combined trade log.
13. ✅ **`applymap` deprecated** — replaced with `.map()`.
14. ✅ **DNA Analysis page blank** — normalized symbol/timeframe parsing from filenames.
15. ✅ **`argparse` % symbol error** — replaced `%` with the word "percent" in all help strings.
16. ✅ **Login loop** — dashboard layout uses `window.location.replace` + `sessionStorage` bypass flag; API interceptor no longer auto-redirects.
17. ✅ **`isAdmin is not a function`** — exported from `lib/auth.ts`.
18. ✅ **`UserUpdate` missing** — added to `schemas.py`.
19. ✅ **`require_admin` missing** — added to `auth.py`.
20. ✅ **`User` object has no attribute `role`** — added `role` + `last_login` columns to the model.

---

## 7. 🌐 Full-Stack Web Platform (Latest Work)

### Location: `C:\Users\PC\GenomeX\genx-website\`

### Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  BROWSER                                                     │
│  (marketing pages + auth + live trading terminal)            │
└─────────────────────────────────────────────────────────────┘
              │                          │
              ▼                          ▼
    ┌──────────────────┐      ┌──────────────────────┐
    │  Next.js 14      │◄────►│  FastAPI             │
    │  (Frontend)      │ REST │  (Backend)           │
    │                  │ + WS │                      │
    │  - React 18      │      │  - JWT auth          │
    │  - Tailwind      │      │  - 7 routers         │
    │  - Recharts      │      │  - WebSocket         │
    │  - lucide-react  │      │  - File watcher      │
    └──────────────────┘      └──────────────────────┘
                                       │
                                       ▼
                            ┌──────────────────────┐
                            │  GenX Files (ro)     │
                            │  - live_results/     │
                            │  - dna_results/      │
                            │  - optimized_str...  │
                            │  - research_data/    │
                            │  - mining_results/   │
                            │  - audit_outputs/    │
                            └──────────────────────┘
```

### Directory Structure

```
genx-website/
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py                # FastAPI entry + WebSocket
│   │   ├── config.py              # Settings (pydantic-settings)
│   │   ├── database.py            # SQLAlchemy + SQLite
│   │   ├── models.py              # User (with role, last_login)
│   │   ├── schemas.py             # Pydantic: UserCreate, UserOut, UserUpdate, Token
│   │   ├── auth.py                # JWT + hash_password + require_admin
│   │   ├── data_loader.py         # GenXDataLoader (reads GenX files)
│   │   ├── dependencies.py        # get_loader (LRU cached)
│   │   ├── websocket_manager.py   # Broadcast connection manager
│   │   ├── file_watcher.py        # Polls live_results/, broadcasts trades + equity
│   │   └── routers/
│   │       ├── __init__.py
│   │       ├── auth_router.py
│   │       ├── dna_router.py
│   │       ├── strategies_router.py
│   │       ├── backtest_router.py
│   │       ├── live_router.py
│   │       ├── mining_router.py
│   │       └── audit_router.py
│   ├── register_admin.py          # Interactive admin creation
│   ├── requirements.txt
│   └── .env
│
├── frontend/
│   ├── app/
│   │   ├── layout.tsx             # Root layout
│   │   ├── page.tsx               # Landing page
│   │   ├── globals.css
│   │   ├── login/page.tsx         # Login + register
│   │   ├── vision/page.tsx
│   │   ├── strategies/page.tsx
│   │   ├── research/page.tsx
│   │   └── (dashboard)/
│   │       ├── layout.tsx         # Auth-protected shell
│   │       └── dashboard/
│   │           ├── page.tsx       # → renders <LiveTerminal />
│   │           ├── live/page.tsx
│   │           ├── mining/page.tsx
│   │           ├── audit/page.tsx
│   │           └── users/page.tsx # Admin-only
│   ├── components/
│   │   ├── Nav.tsx                # Auth-aware navigation
│   │   └── LiveTerminal.tsx       # Real-time terminal (chart + feed)
│   ├── lib/
│   │   ├── api.ts                 # Axios client (no auto-redirect)
│   │   ├── auth.ts                # getToken, isAdmin, decodeToken
│   │   └── useLiveTrades.ts       # WebSocket hook for trades
│   ├── next.config.js
│   ├── tailwind.config.js
│   ├── postcss.config.js
│   ├── tsconfig.json
│   └── package.json
│
└── docker-compose.yml (optional)
```

### Backend `.env`

```
GENX_ROOT=C:/Users/PC/GenomeX/genX-feature-dashboard-enhancement/genX-feature-dashboard-enhancement
JWT_SECRET=change-me-to-a-long-random-string
JWT_ALGORITHM=HS256
JWT_EXPIRES_MINUTES=1440
DATABASE_URL=sqlite:///./genx.db
ALLOWED_ORIGINS=http://localhost:3000
```

### API Endpoints

| Method | Path | Auth | Purpose |
|:-------|:-----|:-----|:--------|
| `GET` | `/` | No | Health check |
| `GET` | `/health` | No | Health check |
| `POST` | `/api/auth/register` | No | Create user (first = admin) |
| `POST` | `/api/auth/token` | No | Get JWT |
| `GET` | `/api/auth/me` | Yes | Current user |
| `GET` | `/api/auth/users` | Admin | List all users |
| `PATCH` | `/api/auth/users/{id}` | Admin | Update role / active |
| `GET` | `/api/dna/list` | Yes | List all DNA profiles |
| `GET` | `/api/dna/{symbol}` | Yes | Get DNA for symbol |
| `GET` | `/api/strategies` | Yes | List strategies |
| `GET` | `/api/strategies/optimized` | Yes | List optimized params |
| `GET` | `/api/backtest/summaries` | Yes | Backtest summaries |
| `GET` | `/api/live/sessions` | Yes | List live sessions |
| `GET` | `/api/live/sessions/{id}` | Yes | Session details |
| `GET` | `/api/mining/runs` | Yes | List mining runs |
| `GET` | `/api/mining/runs/{id}` | Yes | Mining run details |
| `GET` | `/api/audit/reports` | Yes | List audit reports |
| `WS` | `/ws/live` | — | WebSocket stream |

### WebSocket Messages

```json
{"type": "hello", "message": "Connected to GenX live stream"}
{"type": "heartbeat"}
{"type": "trade", "data": {ticket, symbol, action, entry_price, exit_price, pnl, status, ...}}
{"type": "equity", "data": {session_id, equity, balance, timestamp}}
```

### Frontend Pages

- `/` — Landing (hero, pillars, CTA)
- `/vision` — Methodology + 8 chromosomes
- `/strategies` — Strategy catalogue
- `/research` — Mining & ML overview
- `/login` — Login / register
- `/dashboard` — Live terminal (real-time equity + trade feed)
- `/dashboard/live` — Live sessions browser
- `/dashboard/mining` — Mining runs viewer
- `/dashboard/audit` — Audit reports
- `/dashboard/users` — Admin user management

### Key Frontend Files

- `lib/auth.ts` — `saveToken`, `getToken`, `clearToken`, `isAuthenticated`, `decodeToken`, `getRole`, `isAdmin`
- `lib/api.ts` — Axios client with Bearer token interceptor; **no auto-redirect** on 401
- `lib/useLiveTrades.ts` — WebSocket hook returning `{trades, equityPoints, connected}`
- `components/Nav.tsx` — Auth-aware nav (Sign in / Dashboard / Sign out)
- `components/LiveTerminal.tsx` — Real-time terminal with KPI ribbon, equity chart, trade feed, drawer inspector

---

## 8. 🎬 Live Terminal Design (Latest UI)

**Design palette:**
- Background: `#0a0d14` (deep charcoal)
- Surface: `#111625`
- Positive: `#10b981` (emerald)
- Negative: `#ef4444` (coral)
- Accent: `#06b6d4` (cyan)
- Warning: `#f59e0b` (amber)

**Layout:**
- Top header: GENX TERMINAL + LIVE/DISCONNECTED badge
- KPI ribbon: Equity, Realized PnL, Unrealized PnL, Win Rate, Max Drawdown, Open/Closed
- Left panel (8 cols): Equity area chart (cyan gradient), Realized balance line (gray), High-watermark (rose dashed), ReferenceLine at start
- Right panel (4 cols): Trade feed with search + filter (ALL/BUY/SELL/WINS/LOSSES)
- Trade drawer: click a trade → slide-in from right

---

## 9. 🔍 Dataset & Model State

### Expected after first run

| Metric | Target | Notes |
|:-------|:-------|:------|
| Closed trades in `research_data/trades.jsonl` | ≥ 1,000 | For statistical significance |
| Unique symbols | ≥ 8 | Diversification |
| Unique strategies | ≥ 6 | Strategy diversity |
| Backtest reports | ~342 | Strategy × symbol × timeframe |
| Optimized params (`_final.json`) | ~58 | Only for top combos |
| DNA profiles | 48 | 1 per symbol × timeframe |
| Live sessions | grows over time | Each engine run = one session |
| ML models (`trade_models/per_symbol/`) | 1 per symbol with ≥ 50 samples | |

### Known data observations

- **BUY bias** — the engine historically opens ~80% BUY trades. Consider trend filter or regime-aware selection to correct.
- **BreakX 1800** has the highest PnL but a low win rate (few big wins).
- **FX Vol 60/80/99** are the most consistent symbols.
- **Scalping VWAP+StochRSI** and **Trend Following ADX (default)** underperform — candidates for disabling.
- **Scalping RSI+VWMA (tuned)** has the highest win rate (~83%).

---

## 10. 🎯 Roadmap — Levels 0 to 5

We follow a quant-firm research protocol, tracked in an interactive dashboard.

### Level 0 – Execution Integrity ⚙️ (In Progress)
- [x] L0-1: Verify live trades match backtest signals (indexed lookup script ready, `audit_suite.py verify-live`)
- [x] L0-2: Add slippage/commission model to backtests (`audit_suite.py add-costs`)
- [x] L0-3: Reconcile stale trades from MT5 history (`audit_suite.py reconcile-stale`)

### Level 1 – Data Quality 🧹 (In Progress)
- [x] L1-1: Populate research DB completely (`audit_suite.py sync`)
- [x] L1-2: Remove duplicate tickets (fingerprint-based dedup)
- [x] L1-3: Fix time mismatches (entry < exit, no future)
- [x] L1-4: Version datasets (timestamped snapshots)

### Level 2 – Risk Management 🛡️ (Partial)
- [x] Breakeven trigger (TP-distance-based)
- [x] Profit lock fraction
- [ ] Tune breakeven per symbol
- [ ] Volatility-scaled position sizing
- [ ] Cap exposure per symbol/strategy/regime

### Level 3 – ML Filtering 🧠 (Partial)
- [x] Per-symbol predictors (Random Forest)
- [x] SHAP explanations
- [x] Live engine integration (`--use-ml-filter`)
- [ ] Evaluate live win-rate improvement

### Level 4 – Regime Awareness 🌊 (Partial)
- [x] Live regime detection (5 regimes per cycle)
- [x] Parameter adjustment per regime
- [ ] Regime-aware strategy selection
- [ ] Disable strategies in losing regimes
- [ ] Weight allocation by regime performance

### Level 5 – Portfolio Construction 📊 (Not Started)
- [ ] Inter-symbol correlation matrix
- [ ] Risk-parity allocation
- [ ] Portfolio-level Sharpe optimisation

### Weekly Sprint Plan
- **Week 1 — Diagnose** — Run audit + dataset overview, log findings
- **Week 2 — Stabilize** — Fix stale, dedup, enable ML filter, retrain predictors
- **Week 3 — Adapt** — Enable regime-aware selection, disable losing strategies
- **Week 4 — Optimize** — Correlation matrix, risk-parity, portfolio Sharpe

### KPI Targets

| KPI | Target |
|:----|:-------|
| Live Win Rate | ≥ 55% |
| Portfolio Sharpe | ≥ 1.5 |
| Max Drawdown | ≤ 15% |
| ML Accept Rate | 40–60% |
| Stale Ratio | < 5% |
| Strategies with Sharpe > 1 | ≥ 6 |
| Closed Trades | ≥ 1,000 |
| Symbols Covered | ≥ 8 |

---

## 11. 🎯 Active Development Context — Where We Are

### Last Completed Step
- ✅ **Full-stack web platform is running end-to-end** at:
  - Backend: `http://localhost:8000`
  - Frontend: `http://localhost:3000`
  - WebSocket: `ws://localhost:8000/ws/live` (working, green dot in sidebar)
- ✅ **File watcher** is broadcasting live changes from `live_results/`
- ✅ **Login + auth + roles + admin users page** working
- ✅ **Marketing pages** rendered with full Tailwind styling
- ✅ **Live Terminal component** (`LiveTerminal.tsx`) is coded and ready

### Last Bug Being Investigated
- **`dashboard/page.tsx` was showing the OLD Overview page instead of the LiveTerminal.**
- The file was verified to be `"use client"; import LiveTerminal; export default function DashboardPage() { return <LiveTerminal />; }` — but the UI wasn't updating.
- Next.js was suspected to be serving a stale `.next/` cache.

### Immediate Fix to Apply
1. Confirm `frontend/app/(dashboard)/dashboard/page.tsx` contains exactly:
   ```tsx
   "use client";
   import LiveTerminal from "@/components/LiveTerminal";
   export default function DashboardPage() {
     return <LiveTerminal initialEquity={100000} />;
   }
   ```
2. Confirm `frontend/components/LiveTerminal.tsx` and `frontend/lib/useLiveTrades.ts` exist.
3. Clean rebuild:
   ```cmd
   taskkill /F /IM node.exe
   rd /s /q .next
   rd /s /q node_modules\.cache
   npm run dev
   ```
4. Hard refresh browser (`Ctrl+Shift+R`).

### Then Continue
- If LiveTerminal still doesn't render, the next suspects are:
  - Missing `lucide-react` package → `npm install lucide-react`
  - Wrong import alias `@/` in `tsconfig.json`
  - JSX syntax error in `LiveTerminal.tsx`

---

## 12. 📦 Git State

- **Main repo (GenX)**: `https://github.com/Israel-Kindudi/genX.git`
- **Latest branch**: `feature/dashboard-enhancement`
- **Website repo**: (to be initialized at `genx-website/`)

**Commit message convention:**
```
feat: <description>
fix: <description>
perf: <description>
chore: <description>
docs: <description>
refactor: <description>
```

---

## 13. 🧠 Working Environment

- **OS**: Windows 11
- **Python**: 3.12 (venv at `C:\Users\PC\GenomeX\genx-website\backend\venv` and `C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\venv`)
- **Node**: ≥ 18.17 (Next.js 14 requires this)
- **MT5 terminal**: Weltrade Demo (login: WELTRADE ID 1671174, Server: Weltrade-Demo, Balance ~$42 at last check)
- **Broker symbol suffixes**: Forex uses `_i` (e.g., `EURUSD_i`)
- **Working paths**:
  - Main GenX: `C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement`
  - Website: `C:\Users\PC\GenomeX\genx-website`

---

## 14. 🎓 Role & Philosophy

We operate GenX like a **small quant firm**:

1. **Measure honestly** — no self-deception.
2. **Diversify aggressively** — no single point of failure.
3. **Adapt continuously** — weekly retraining is not optional.
4. **Risk first, profit second** — survival > returns.

**The core insight:** A quant firm is not a collection of strategies. It is a **research engine**. The strategy is the output, not the input. The real asset is:
- Clean, versioned data
- Rigorous validation
- Fast iteration loops
- Honest attribution

---

## 15. 🎯 What to Do First in the New Chat

1. **Paste this document** as the first message (or attach it).
2. Then state exactly what you want to do next:
   - "The dashboard shows the old overview page — help me fix it"
   - "Continue to Level 3 — Evaluate the ML filter live"
   - "Deploy the website to production"
   - "Add the real-time trade feed hover-pause + tick-rate slider"
   - "Add the DNA comparison visualizer"
   - Anything else

The new assistant will have:
- The complete project structure
- The full command reference
- All solved bugs
- The current state of the code
- The roadmap and KPI targets
- The exact next step to take

**You will not lose any context.** 🧬🚀

---

*End of Context Document — Save as `GENX_CONTEXT.md`*