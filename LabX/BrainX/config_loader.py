"""
Config loader + symbol class resolver.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Dict, List, Optional

import yaml

log = logging.getLogger("config")

CONFIG_PATH = Path(os.getenv("BREAKX_CONFIG", "config.yaml"))


@dataclass
class SymbolConfig:
    base_lots_per_strength: float = 0.10
    stack_children: int = 5
    max_position_lots: float = 2.0
    max_open_positions: int = 6
    max_risk_pct: float = 1.0
    min_confidence: float = 0.60
    max_daily_loss_pct: float = 3.0
    atr: float = 4.32
    atr_multiplier: float = 1.0
    stop_atr_mult: float = 1.5
    tp_atr_mult: float = 3.0
    break_even_at_r: float = 0.75
    profit_lock_at_r: float = 1.5
    trailing_start_r: float = 1.0
    trailing_atr_mult: float = 1.0
    scale_out_at_r: float = 1.0
    scale_out_pct: float = 0.5
    broker: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "SymbolConfig":
        valid = {f.name for f in fields(cls)}
        clean = {k: v for k, v in d.items() if k in valid}
        return cls(**clean)

    def merge(self, other: dict) -> "SymbolConfig":
        base = {f.name: getattr(self, f.name) for f in fields(self)
                if f.name != "broker"}
        base.update({k: v for k, v in other.items()
                     if k in {f.name for f in fields(self)} and k != "broker"})
        out = SymbolConfig(**base)
        out.broker = {**(self.broker or {}), **(other.get("broker") or {})}
        return out


@dataclass
class SymbolClass:
    name: str
    pattern: str
    priority: int
    config: SymbolConfig
    compiled: re.Pattern = field(init=False)

    def __post_init__(self):
        try:
            self.compiled = re.compile(self.pattern, re.IGNORECASE)
        except re.error as e:
            log.error(f"bad pattern in class {self.name}: {e}")
            self.compiled = re.compile(".*")


@dataclass
class RuntimeConfig:
    equity: float = 10_000.0
    brainx_interval: float = 0.15
    brainx_window: int = 200
    z_entry: float = 2.0
    z_strong: float = 3.0
    min_confidence: float = 0.55
    jump_sigma: float = 3.0
    cooldown_s: float = 0.8
    monitor_refresh_hz: int = 8


@dataclass
class MT5Config:
    login: Optional[int] = None
    password: Optional[str] = None
    server: Optional[str] = None
    path: Optional[str] = None
    timeframe: str = "M1"
    history_bars: int = 1000
    tick_interval: float = 0.2
    bar_poll_interval: float = 1.0
    magic: int = 600001
    execution: bool = True
    force_synthetic: bool = False


@dataclass
class PromConfig:
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 9101
    namespace: str = "breakx"


@dataclass
class MonitorConfig:
    max_events: int = 500
    max_log_lines: int = 18


@dataclass
class AppConfig:
    runtime: RuntimeConfig
    mt5: MT5Config
    prometheus: PromConfig
    monitor: MonitorConfig
    symbol_classes: List[SymbolClass]
    symbol_overrides: Dict[str, dict]


def load_config(path: Optional[Path] = None) -> AppConfig:
    p = path or CONFIG_PATH
    if not p.exists():
        log.warning(f"{p} not found — using defaults")
        raw = {}
    else:
        raw = yaml.safe_load(p.read_text()) or {}

    runtime = RuntimeConfig(**(raw.get("runtime") or {}))
    mt5 = MT5Config(**(raw.get("mt5") or {}))
    prom = PromConfig(**(raw.get("prometheus") or {}))
    mon = MonitorConfig(**(raw.get("monitor") or {}))

    if os.getenv("MT5_LOGIN"):
        mt5.login = int(os.getenv("MT5_LOGIN"))
    if os.getenv("MT5_PASSWORD"):
        mt5.password = os.getenv("MT5_PASSWORD")
    if os.getenv("MT5_SERVER"):
        mt5.server = os.getenv("MT5_SERVER")
    if os.getenv("MT5_PATH"):
        mt5.path = os.getenv("MT5_PATH")
    if os.getenv("MT5_FORCE_SYNTHETIC") == "1":
        mt5.force_synthetic = True
    if os.getenv("MT5_EXECUTION") == "0":
        mt5.execution = False

    classes: List[SymbolClass] = []
    for name, spec in (raw.get("symbol_classes") or {}).items():
        cfg = SymbolConfig.from_dict(spec)
        classes.append(SymbolClass(
            name=name,
            pattern=spec.get("pattern", ".*"),
            priority=int(spec.get("priority", 0)),
            config=cfg,
        ))
    classes.sort(key=lambda c: c.priority, reverse=True)
    if not classes:
        classes = [SymbolClass("default", ".*", 0, SymbolConfig())]

    overrides = raw.get("symbols") or {}

    return AppConfig(runtime=runtime, mt5=mt5, prometheus=prom, monitor=mon,
                     symbol_classes=classes, symbol_overrides=overrides)


def match_class(symbol: str, classes: List[SymbolClass]) -> SymbolClass:
    for cls in classes:
        if cls.compiled.match(symbol):
            return cls
    return classes[-1]


def resolve_symbol_config(symbol: str, cfg: AppConfig,
                          broker_specs: Optional[dict] = None) -> SymbolConfig:
    cls = match_class(symbol, cfg.symbol_classes)
    base = cls.config
    override = cfg.symbol_overrides.get(symbol) or {}
    resolved = base.merge(override)
    if broker_specs:
        resolved.broker = {**(resolved.broker or {}), **broker_specs}
        # infer ATR from broker specs if available
        atr = broker_specs.get("atr_m1_14")
        if atr and atr > 0:
            resolved.atr = float(atr) * resolved.atr_multiplier
    return resolved


def resolve_all(symbols: List[str], cfg: AppConfig, broker_spec_lookup=None
                ) -> Dict[str, SymbolConfig]:
    out: Dict[str, SymbolConfig] = {}
    for s in symbols:
        specs = broker_spec_lookup(s) if broker_spec_lookup else None
        out[s] = resolve_symbol_config(s, cfg, specs)
    return out