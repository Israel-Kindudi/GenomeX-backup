# quant_bt/core/events.py
"""Event types for the backtesting engine."""
import pandas as pd
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


# =============================================================================
# ENUMS
# =============================================================================

class OrderType(Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class OrderSide(Enum):
    BUY = 1
    SELL = -1


class OrderStatus(Enum):
    PENDING = "pending"
    FILLED = "filled"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


# =============================================================================
# EVENT DATACLASSES
# =============================================================================

@dataclass
class Bar:
    """A single OHLCV bar with optional spread."""
    timestamp: pd.Timestamp
    open: float
    high: float
    low: float
    close: float
    volume: float
    spread: Optional[float] = None


@dataclass
class Order:
    """A pending or filled order."""
    id: str
    timestamp: pd.Timestamp
    symbol: str
    side: OrderSide
    type: OrderType
    quantity: float
    price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    status: OrderStatus = OrderStatus.PENDING
    filled_qty: float = 0.0
    avg_fill_price: float = 0.0
    metadata: dict = field(default_factory=dict)


@dataclass
class Fill:
    """Execution record for (part of) an order."""
    order_id: str
    timestamp: pd.Timestamp
    symbol: str
    side: OrderSide
    quantity: float
    price: float
    commission: float
    slippage: float
    reason: str


@dataclass
class Signal:
    """A trading signal from a strategy."""
    timestamp: pd.Timestamp
    symbol: str
    direction: int                    # 1 long, -1 short, 0 flat
    strength: float = 1.0
    size_hint: float = 1.0
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    metadata: dict = field(default_factory=dict)