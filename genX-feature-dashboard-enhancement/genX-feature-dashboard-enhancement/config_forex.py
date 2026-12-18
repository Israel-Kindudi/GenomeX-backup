"""
Forex configuration — used by the parameterized engine when market_type="forex".
Kept separate from config.py so synthetic and forex runs can be tuned independently.
"""

# --- Broker suffix and symbol list ---
FOREX_SUFFIX = "_i"

FOREX_SYMBOLS = [
    # Majors
    "EURUSD_i", "GBPUSD_i", "USDJPY_i", "USDCHF_i", "USDCAD_i",
    "AUDUSD_i", "NZDUSD_i",
    # Crosses
    "EURGBP_i", "EURJPY_i", "GBPJPY_i", "AUDJPY_i", "EURAUD_i",
    "EURCHF_i", "GBPCHF_i",
]

# Metals/commodities — optional, disabled in v1
FOREX_METALS = [
    "XAUUSD_i", "XAGUSD_i", "XBRUSD_i", "XTIUSD_i", "XPDUSD_i", "XPTUSD_i",
]

# All tradable instruments
FOREX_ALL = FOREX_SYMBOLS + FOREX_METALS

# --- Capital and risk ---
FOREX_INITIAL_CAPITAL = 10000
FOREX_RISK_PER_TRADE = 1.0    # percent

# --- Data ---
DATA_DIR_FOREX = "data/forex_data"

# --- Session windows (UTC hours) ---
# Matches LiveRegimeDetector classification. Change only if the detector changes.
FOREX_SESSIONS = {
    "ASIAN":        (0, 8),
    "LONDON":       (8, 13),
    "NY_OVERLAP":   (13, 17),
    "NY_AFTERNOON": (17, 22),
    "DEAD_ZONE":    (22, 24),
}

# --- Trading policy ---
FOREX_TRADE_WEEKENDS = False       # hard skip Sat/Sun
FOREX_TRADE_ASIAN = True           # if False, skip entries during ASIAN session
FOREX_TRADE_DEAD_ZONE = False      # if True, allow entries during DEAD_ZONE (22:00-00:00 UTC)

# --- Timeframes (placeholder — same derivation logic as synthetics) ---
FOREX_STRATEGY_TIMEFRAMES = {
    "Scalping RSI+VWMA (default)":      "M15",
    "Scalping RSI+VWMA (tuned)":        "M15",
    "Scalping (default)":               "M5",
    "Scalping DMI+MACD (default)":      "M15",
    "Scalping DMI+MACD (tuned)":        "M15",
    "Scalping BB+MACD+TM (default)":    "M15",
    "Scalping BB+MACD+TM (tuned)":      "M15",
    "Scalping HMA+Stoch (default)":     "M5",
    "Scalping HMA+Stoch (tuned)":       "M5",
    "Scalping VWAP+StochRSI (default)": "M15",
    "Scalping VWAP+StochRSI (tuned)":   "M15",
    "Trend Following (default)":        "H1",
    "Trend Following (tuned)":          "H1",
    "Trend Following ADX (default)":    "H1",
    "Trend Following ADX (tuned)":      "H4",
    "Trend VWMA+SOTT (default)":        "H1",
    "Trend VWMA+SOTT (tuned)":          "H1",
    "Trend PMax+NSM (default)":         "H1",
    "Trend PMax+NSM (tuned)":           "H1",
    "Trend Aroon+RSI+SMA (default)":    "H1",
    "Trend Aroon+RSI+SMA (tuned)":      "H1",
}

# --- Symbol class lookup (for pip math in logs) ---
# Used only for display — not for sizing. Sizing uses MT5 tick_value/tick_size.
FOREX_SYMBOL_CLASS = {}
for s in ["EURUSD_i","GBPUSD_i","AUDUSD_i","NZDUSD_i","USDCAD_i","USDCHF_i",
          "EURGBP_i","EURAUD_i","EURCHF_i","GBPCHF_i"]:
    FOREX_SYMBOL_CLASS[s] = {"digits": 5, "pip_points": 10, "unit": "pip"}
for s in ["USDJPY_i","EURJPY_i","GBPJPY_i","AUDJPY_i"]:
    FOREX_SYMBOL_CLASS[s] = {"digits": 3, "pip_points": 10, "unit": "pip"}
for s in ["XAUUSD_i","XBRUSD_i","XTIUSD_i","XPDUSD_i","XPTUSD_i"]:
    FOREX_SYMBOL_CLASS[s] = {"digits": 3, "pip_points": 10, "unit": "point"}
FOREX_SYMBOL_CLASS["XAGUSD_i"] = {"digits": 5, "pip_points": 10, "unit": "point"}

# --- Weekend guard ---
def is_forex_market_open(now_utc):
    """
    Forex is closed from Friday 21:00 UTC to Sunday 21:00 UTC.
    Returns True if trading is allowed at `now_utc`.
    """
    import datetime as _dt
    wd = now_utc.weekday()  # 0=Mon ... 6=Sun
    if wd == 5:              # Saturday
        return False
    if wd == 6:              # Sunday
        return now_utc.hour >= 21
    if wd == 4:              # Friday
        return now_utc.hour < 21
    return True


def is_forex_session_allowed(session, cfg=None):
    """
    Return True if entries are permitted in the given session
    according to FOREX_TRADE_ASIAN / FOREX_TRADE_DEAD_ZONE flags.
    """
    if session == "ASIAN" and not FOREX_TRADE_ASIAN:
        return False
    if session == "DEAD_ZONE" and not FOREX_TRADE_DEAD_ZONE:
        return False
    return True