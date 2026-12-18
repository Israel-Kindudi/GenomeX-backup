"""
The full GenX Quant Firm roadmap as structured data.

Each item has:
- id:              unique identifier (Level-Number)
- title:           short description
- description:     longer explanation
- metric:          measurable success criterion
- estimated_minutes: expected effort
- category:        'setup' | 'data' | 'code' | 'analysis' | 'decision' | 'research'
- depends_on:      list of item ids that must be done first (optional)
- link:            optional reference URL or file
"""

LEVELS = {
    0: {
        "name": "Level 0 – Execution Integrity",
        "icon": "⚙️",
        "description": "Live trades must match backtest logic before anything else works.",
        "color": "#ff4b4b",
        "items": [
            {
                "id": "L0-1",
                "title": "Verify live trades match backtest signals",
                "description": "Confirm that entry logic, SL/TP calculation, and direction are identical in backtest and live.",
                "metric": "Δ entries/backtest < 5%",
                "estimated_minutes": 60,
                "category": "code",
                "depends_on": [],
                "link": "",
            },
            {
                "id": "L0-2",
                "title": "Add slippage/commission model to backtests",
                "description": "Simulate spread, commission, and slippage so backtest PnL is realistic.",
                "metric": "Backtest PnL within 20% of live",
                "estimated_minutes": 120,
                "category": "code",
                "depends_on": ["L0-1"],
                "link": "",
            },
            {
                "id": "L0-3",
                "title": "Reconcile stale trades from MT5 history",
                "description": "Every stale trade must be recovered from MT5 history and have a real PnL.",
                "metric": "Stale ratio < 5%",
                "estimated_minutes": 90,
                "category": "code",
                "depends_on": [],
                "link": "",
            },
        ],
    },
    1: {
        "name": "Level 1 – Data Quality",
        "icon": "🧹",
        "description": "Clean, versioned, and complete data is the foundation.",
        "color": "#ffa500",
        "items": [
            {
                "id": "L1-1",
                "title": "Populate research DB completely",
                "description": "Bridge backtest reports + auto-sync live sessions to trades.jsonl.",
                "metric": "≥ 1,000 closed trades",
                "estimated_minutes": 60,
                "category": "data",
                "depends_on": [],
                "link": "backtest/import_reports_to_db.py",
            },
            {
                "id": "L1-2",
                "title": "Remove duplicate tickets",
                "description": "Deduplicate by ticket; enforce unique IDs across backtest and live.",
                "metric": "0 duplicates",
                "estimated_minutes": 30,
                "category": "data",
                "depends_on": ["L1-1"],
                "link": "",
            },
            {
                "id": "L1-3",
                "title": "Fix time mismatches",
                "description": "Ensure entry_time < exit_time and no future timestamps.",
                "metric": "0 violations",
                "estimated_minutes": 30,
                "category": "data",
                "depends_on": ["L1-1"],
                "link": "",
            },
            {
                "id": "L1-4",
                "title": "Version datasets",
                "description": "Save mining outputs with timestamps for reproducibility.",
                "metric": "Every run timestamped",
                "estimated_minutes": 60,
                "category": "data",
                "depends_on": [],
                "link": "mining/pipeline.py",
            },
        ],
    },
    2: {
        "name": "Level 2 – Risk Management",
        "icon": "🛡️",
        "description": "Survive first. Profit second.",
        "color": "#ffd700",
        "items": [
            {
                "id": "L2-1",
                "title": "Tune breakeven trigger per symbol",
                "description": "Replace global breakeven with symbol-specific trigger calibrated from historical volatility.",
                "metric": "Win rate +3 pts",
                "estimated_minutes": 120,
                "category": "analysis",
                "depends_on": ["L1-1"],
                "link": "",
            },
            {
                "id": "L2-2",
                "title": "Volatility-scaled position sizing",
                "description": "Size positions inversely to ATR so risk per trade is constant.",
                "metric": "PnL volatility ↓ 30%",
                "estimated_minutes": 90,
                "category": "code",
                "depends_on": ["L1-1"],
                "link": "",
            },
            {
                "id": "L2-3",
                "title": "Cap exposure per symbol / strategy / regime",
                "description": "Prevent concentration by limiting simultaneous exposure.",
                "metric": "Max exposure 30%",
                "estimated_minutes": 60,
                "category": "code",
                "depends_on": [],
                "link": "",
            },
        ],
    },
    3: {
        "name": "Level 3 – ML Filtering",
        "icon": "🧠",
        "description": "Reject bad trades before they happen.",
        "color": "#00d4ff",
        "items": [
            {
                "id": "L3-1",
                "title": "Train per-symbol predictors",
                "description": "Random Forest per symbol, ≥ 50 samples each.",
                "metric": "≥ 8 models, acc > 0.55",
                "estimated_minutes": 90,
                "category": "research",
                "depends_on": ["L1-1"],
                "link": "mining/per_symbol_predictor.py",
            },
            {
                "id": "L3-2",
                "title": "Add SHAP-based trade explanations",
                "description": "Every rejected trade should show which features drove the rejection.",
                "metric": "SHAP plot per trade",
                "estimated_minutes": 120,
                "category": "research",
                "depends_on": ["L3-1"],
                "link": "mining/shap_explainer.py",
            },
            {
                "id": "L3-3",
                "title": "Evaluate live win-rate improvement",
                "description": "Run A/B: filtered vs unfiltered live sessions.",
                "metric": "+5 pts win rate",
                "estimated_minutes": 180,
                "category": "analysis",
                "depends_on": ["L3-1"],
                "link": "scripts/compare_filtered_vs_unfiltered.py",
            },
        ],
    },
    4: {
        "name": "Level 4 – Regime Awareness",
        "icon": "🌊",
        "description": "Adapt strategy selection to the market state.",
        "color": "#00ff88",
        "items": [
            {
                "id": "L4-1",
                "title": "Regime-aware strategy selection",
                "description": "Enable only the strategies that historically win in the current regime.",
                "metric": "Sharpe +15%",
                "estimated_minutes": 120,
                "category": "code",
                "depends_on": ["L3-1", "L1-1"],
                "link": "",
            },
            {
                "id": "L4-2",
                "title": "Disable strategies in losing regimes",
                "description": "Turn off a strategy when its recent regime-specific PnL is negative.",
                "metric": "Max DD ↓ 20%",
                "estimated_minutes": 60,
                "category": "analysis",
                "depends_on": ["L4-1"],
                "link": "",
            },
            {
                "id": "L4-3",
                "title": "Weight allocation by regime performance",
                "description": "Allocate more capital to strategies that perform well in the current regime.",
                "metric": "Portfolio Sharpe > 1.5",
                "estimated_minutes": 90,
                "category": "code",
                "depends_on": ["L4-1"],
                "link": "",
            },
        ],
    },
    5: {
        "name": "Level 5 – Portfolio Construction",
        "icon": "📊",
        "description": "Optimize the whole, not the parts.",
        "color": "#a855f7",
        "items": [
            {
                "id": "L5-1",
                "title": "Compute inter-symbol correlation",
                "description": "Build a correlation matrix to identify redundant exposure.",
                "metric": "Avg correlation < 0.6",
                "estimated_minutes": 60,
                "category": "analysis",
                "depends_on": ["L1-1"],
                "link": "",
            },
            {
                "id": "L5-2",
                "title": "Risk-parity allocation",
                "description": "Allocate by inverse volatility, not equal weight.",
                "metric": "Sharpe +10%",
                "estimated_minutes": 90,
                "category": "code",
                "depends_on": ["L5-1"],
                "link": "",
            },
            {
                "id": "L5-3",
                "title": "Portfolio-level Sharpe optimization",
                "description": "Optimize the portfolio, not the individual strategies.",
                "metric": "Sharpe > 2.0",
                "estimated_minutes": 120,
                "category": "research",
                "depends_on": ["L5-2"],
                "link": "",
            },
        ],
    },
}


KPI_TARGETS = {
    "live_win_rate": {
        "label": "Live Win Rate",
        "current": None,
        "target": 55,
        "unit": "%",
        "inverse": False,
        "description": "Percentage of closed trades that end in profit.",
    },
    "sharpe_ratio": {
        "label": "Portfolio Sharpe",
        "current": None,
        "target": 1.5,
        "unit": "",
        "inverse": False,
        "description": "Risk-adjusted return on the entire portfolio.",
    },
    "max_drawdown": {
        "label": "Max Drawdown",
        "current": None,
        "target": 15,
        "unit": "%",
        "inverse": True,
        "description": "Largest peak-to-trough decline on equity.",
    },
    "ml_accept_rate": {
        "label": "ML Accept Rate",
        "current": None,
        "target": 50,
        "unit": "%",
        "inverse": False,
        "description": "Percentage of signals accepted by the ML filter.",
    },
    "stale_ratio": {
        "label": "Stale Trade Ratio",
        "current": None,
        "target": 5,
        "unit": "%",
        "inverse": True,
        "description": "Percentage of trades lost to execution issues.",
    },
    "strategies_sharpe_gt_1": {
        "label": "Strategies Sharpe > 1",
        "current": None,
        "target": 6,
        "unit": "",
        "inverse": False,
        "description": "Number of strategies with Sharpe > 1 on OOS data.",
    },
    "closed_trades": {
        "label": "Closed Trades",
        "current": None,
        "target": 1000,
        "unit": "",
        "inverse": False,
        "description": "Total closed trades in the research database.",
    },
    "symbols_covered": {
        "label": "Symbols Covered",
        "current": None,
        "target": 8,
        "unit": "",
        "inverse": False,
        "description": "Number of distinct symbols traded.",
    },
}


PHASES = [
    {
        "week": "Week 1",
        "title": "Diagnose",
        "focus": "Understand where we are. No changes yet.",
        "tasks": [
            "Run `analysis/dataset_overview.py`",
            "Run the audit tool (TUI mode)",
            "Compute aggregate PnL by strategy/symbol/regime",
            "Verify live vs backtest delta",
            "Log findings in the Journal",
        ],
    },
    {
        "week": "Week 2",
        "title": "Stabilize",
        "focus": "Fix execution and data quality issues.",
        "tasks": [
            "Fix stale trades",
            "Deduplicate research DB",
            "Enable ML filter live",
            "Retrain per-symbol predictors",
        ],
    },
    {
        "week": "Week 3",
        "title": "Adapt",
        "focus": "Make the system regime-aware.",
        "tasks": [
            "Enable regime-aware strategy selection",
            "Disable losing strategies",
            "Tune breakeven per symbol",
            "Monitor live for one week",
        ],
    },
    {
        "week": "Week 4",
        "title": "Optimize",
        "focus": "Portfolio-level improvements.",
        "tasks": [
            "Compute correlation matrix",
            "Implement risk-parity allocation",
            "Portfolio Sharpe optimization",
            "Publish internal research report",
        ],
    },
]


CATEGORIES = {
    "setup":    {"label": "Setup",    "color": "#a0aec0"},
    "data":     {"label": "Data",     "color": "#f6ad55"},
    "code":     {"label": "Code",     "color": "#63b3ed"},
    "analysis": {"label": "Analysis", "color": "#68d391"},
    "research": {"label": "Research", "color": "#b794f4"},
    "decision": {"label": "Decision", "color": "#f687b3"},
}


def get_all_items():
    """Return a flat list of every item across all levels."""
    items = []
    for level_num, level in LEVELS.items():
        for item in level['items']:
            item_with_level = dict(item)
            item_with_level['level'] = level_num
            item_with_level['level_name'] = level['name']
            items.append(item_with_level)
    return items


def get_total_estimated_minutes():
    """Sum of all estimated_minutes across the roadmap."""
    total = 0
    for item in get_all_items():
        total += item.get('estimated_minutes', 0)
    return total


def get_items_by_category():
    """Group items by category."""
    grouped = {}
    for item in get_all_items():
        cat = item.get('category', 'setup')
        grouped.setdefault(cat, []).append(item)
    return grouped