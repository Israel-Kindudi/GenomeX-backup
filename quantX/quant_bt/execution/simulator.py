# quant_bt/execution/simulator.py
from dataclasses import dataclass
from typing import Optional
import numpy as np
import pandas as pd

from quant_bt.core.events import Bar, Order, Fill, OrderSide, OrderType, OrderStatus
from quant_bt.execution.costs import CostModel


@dataclass
class ExecutionConfig:
    fill_at_open: bool = True
    latency_bars: int = 1
    slippage_on_stops: bool = True
    allow_partial: bool = False
    max_bar_participation: float = 0.1


class ExecutionSimulator:
    def __init__(self, cost_model: CostModel, config: ExecutionConfig = None):
        self.cost_model = cost_model
        self.cfg = config or ExecutionConfig()
        self.order_counter = 0
    
    def next_order_id(self) -> str:
        self.order_counter += 1
        return f"o{self.order_counter}"
    
    def check_stops(self, position, bar: Bar) -> Optional[Fill]:
        """Check if bar's high/low hit SL or TP. Apply spread on stop fills."""
        sl = position.stop_loss
        tp = position.take_profit
        d = position.direction
        
        # Stop loss
        if sl is not None:
            hit = (d == 1 and bar.low <= sl) or (d == -1 and bar.high >= sl)
            if hit:
                # Conservative: stop fills at SL - half_spread × direction
                spread = getattr(bar, 'spread', None) or 0.0
                fill_price = sl - spread / 2 * d if self.cfg.slippage_on_stops else sl
                commission = self.cost_model.compute_commission(fill_price, position.quantity)
                return Fill(
                    order_id=self.next_order_id(),
                    timestamp=bar.timestamp,
                    symbol=position.symbol,
                    side=OrderSide.SELL if d == 1 else OrderSide.BUY,
                    quantity=position.quantity,
                    price=fill_price,
                    commission=commission,
                    slippage=spread / 2 if self.cfg.slippage_on_stops else 0.0,
                    reason="stop_loss",
                )
        
        # Take profit
        if tp is not None:
            hit = (d == 1 and bar.high >= tp) or (d == -1 and bar.low <= tp)
            if hit:
                # TP is limit-like: fill exactly at TP (no spread on the limit side
                # assuming price crosses it)
                commission = self.cost_model.compute_commission(tp, position.quantity)
                return Fill(
                    order_id=self.next_order_id(),
                    timestamp=bar.timestamp,
                    symbol=position.symbol,
                    side=OrderSide.SELL if d == 1 else OrderSide.BUY,
                    quantity=position.quantity,
                    price=tp,
                    commission=commission,
                    slippage=0.0,
                    reason="take_profit",
                )
        
        return None
    
    def execute_order(self, order: Order, bar: Bar) -> Optional[Fill]:
        """Market/limit order execution."""
        if order.status in (OrderStatus.FILLED, OrderStatus.CANCELLED):
            return None
        
        spread = getattr(bar, 'spread', 0) or 0
        
        if order.type == OrderType.MARKET:
            exec_price = bar.open if self.cfg.fill_at_open else bar.close
            # Market order crosses full spread
            exec_price += spread / 2 * (1 if order.side == OrderSide.BUY else -1)
        elif order.type == OrderType.LIMIT:
            if order.price is None:
                return None
            if order.side == OrderSide.BUY and bar.low <= order.price:
                exec_price = min(order.price, bar.open)
            elif order.side == OrderSide.SELL and bar.high >= order.price:
                exec_price = max(order.price, bar.open)
            else:
                return None
        else:
            return None
        
        commission = self.cost_model.compute_commission(exec_price, order.quantity)
        order.status = OrderStatus.FILLED
        order.filled_qty = order.quantity
        order.avg_fill_price = exec_price
        
        return Fill(
            order_id=order.id, timestamp=bar.timestamp,
            symbol=order.symbol, side=order.side,
            quantity=order.quantity, price=exec_price,
            commission=commission, slippage=spread / 2,
            reason='signal',
        )