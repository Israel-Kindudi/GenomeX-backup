# local/mt5_bridge.py
"""
MT5 Execution Bridge — runs on Windows machine with MT5 terminal.

Flow:
  VPS WebSocket → receive signal → execute via MT5 → report fill back
"""
import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Dict, List
import requests
import websockets

try:
    import MetaTrader5 as mt5
except ImportError:
    raise RuntimeError("MetaTrader5 not installed. Run: pip install MetaTrader5")

logger = logging.getLogger(__name__)


@dataclass
class BridgeConfig:
    # VPS
    vps_ws_url: str = "wss://api.yourdomain.com/api/v1/ws/signals"
    vps_rest_url: str = "https://api.yourdomain.com/api/v1"
    api_key: str = ""
    
    # MT5
    mt5_login: int = 0
    mt5_password: str = ""
    mt5_server: str = ""
    mt5_path: Optional[str] = None  # path to terminal64.exe
    
    # Trading
    magic_number: int = 20241015
    max_slippage_points: int = 10
    deviation_pct: float = 0.001
    symbol_suffix: str = ""  # e.g. ".raw", ".m" for broker suffix
    default_volume: float = 0.01
    use_atr_volume: bool = False
    
    # Safety
    max_open_positions: int = 5
    max_daily_loss_pct: float = 5.0
    kill_switch: bool = False  # manual kill switch
    dry_run: bool = False      # paper-trade only


class MT5Bridge:
    def __init__(self, config: BridgeConfig):
        self.cfg = config
        self.session = requests.Session()
        self.session.headers['X-API-Key'] = config.api_key
        self.seen_signal_ids: set = set()
        self._running = True
        self._daily_start_equity: Optional[float] = None
        self._daily_date: Optional[datetime.date] = None
    
    def connect_mt5(self):
        if not mt5.initialize(
            path=self.cfg.mt5_path,
            login=self.cfg.mt5_login,
            password=self.cfg.mt5_password,
            server=self.cfg.mt5_server,
        ):
            err = mt5.last_error()
            raise RuntimeError(f"MT5 init failed: {err}")
        info = mt5.account_info()
        logger.info(f"MT5 connected: account={info.login}, equity={info.equity}, "
                    f"balance={info.balance}")
        self._reset_daily_tracking(info.equity)
    
    def shutdown(self):
        mt5.shutdown()
    
    def _reset_daily_tracking(self, equity: float):
        today = datetime.utcnow().date()
        if self._daily_date != today:
            self._daily_date = today
            self._daily_start_equity = equity
    
    # ============ MT5 OPERATIONS ============
    def get_symbol(self, symbol: str) -> str:
        """Apply broker suffix to symbol."""
        return f"{symbol}{self.cfg.symbol_suffix}"
    
    def get_positions(self) -> List[dict]:
        positions = mt5.positions_get()
        if positions is None:
            return []
        return [p._asdict() for p in positions if p.magic == self.cfg.magic_number]
    
    def count_bridge_positions(self) -> int:
        return len(self.get_positions())
    
    def check_kill_switch(self) -> bool:
        """Global kill switch — close all, stop trading."""
        if self.cfg.kill_switch:
            logger.warning("Kill switch active — refusing all trades")
            return True
        
        # Daily loss limit
        account = mt5.account_info()
        if account is None:
            return True
        
        self._reset_daily_tracking(account.equity)
        if self._daily_start_equity is not None:
            daily_pnl_pct = (
                (account.equity - self._daily_start_equity) /
                self._daily_start_equity * 100
            )
            if daily_pnl_pct <= -self.cfg.max_daily_loss_pct:
                logger.error(
                    f"Daily loss limit hit: {daily_pnl_pct:.2f}% "
                    f"(limit {-self.cfg.max_daily_loss_pct}%)"
                )
                return True
        
        return False
    
    def execute_signal(self, signal: dict) -> Optional[dict]:
        """
        Execute a signal on MT5.
        Returns fill dict to send back to VPS, or None on failure.
        """
        signal_id = signal.get('id') or str(uuid.uuid4())
        
        # Idempotency: don't re-execute
        if signal_id in self.seen_signal_ids:
            logger.debug(f"Duplicate signal {signal_id}, skipping")
            return None
        self.seen_signal_ids.add(signal_id)
        
        # Keep seen set bounded
        if len(self.seen_signal_ids) > 10000:
            self.seen_signal_ids = set(list(self.seen_signal_ids)[-5000:])
        
        if self.check_kill_switch():
            logger.warning(f"Signal {signal_id} rejected by kill switch")
            return self._report_fill(signal_id, 'rejected', reason='kill_switch')
        
        if self.count_bridge_positions() >= self.cfg.max_open_positions:
            logger.warning(f"Max positions reached, rejecting {signal_id}")
            return self._report_fill(signal_id, 'rejected', reason='max_positions')
        
        symbol = self.get_symbol(signal['symbol'])
        direction = signal['direction']  # 1 long, -1 short
        
        # Check symbol availability
        symbol_info = mt5.symbol_info(symbol)
        if symbol_info is None or not symbol_info.visible:
            if not mt5.symbol_select(symbol, True):
                return self._report_fill(
                    signal_id, 'rejected', reason=f'symbol_unavailable:{symbol}'
                )
            symbol_info = mt5.symbol_info(symbol)
        
        # Determine volume
        volume = self._compute_volume(symbol_info, signal)
        volume = self._round_volume(volume, symbol_info)
        
        # Close opposite positions on same symbol
        self._close_opposite(symbol, direction)
        
        # Determine SL/TP
        sl = signal.get('stop_loss')
        tp = signal.get('take_profit')
        
        # Build order
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return self._report_fill(signal_id, 'rejected', reason='no_tick')
        
        if direction == 1:
            order_type = mt5.ORDER_TYPE_BUY
            price = tick.ask
        else:
            order_type = mt5.ORDER_TYPE_SELL
            price = tick.bid
        
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": order_type,
            "price": price,
            "deviation": self.cfg.max_slippage_points,
            "magic": self.cfg.magic_number,
            "comment": f"QS:{signal_id[:8]}",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        
        if sl is not None:
            request['sl'] = sl
        if tp is not None:
            request['tp'] = tp
        
        if self.cfg.dry_run:
            logger.info(f"[DRY RUN] Would send: {request}")
            return self._report_fill(
                signal_id, 'simulated',
                price=price, volume=volume, reason='dry_run',
            )
        
        # Execute
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            err = result.comment if result else 'unknown'
            logger.error(f"Order failed: {err} (retcode={result.retcode if result else 'N/A'})")
            return self._report_fill(
                signal_id, 'failed', reason=err,
                retcode=result.retcode if result else None,
            )
        
        logger.info(f"Order filled: {symbol} vol={volume} @ {result.price} "
                    f"ticket={result.order}")
        
        return self._report_fill(
            signal_id, 'filled',
            price=result.price, volume=volume,
            ticket=result.order, symbol=symbol,
        )
    
    def _compute_volume(self, symbol_info, signal: dict) -> float:
        """Compute position size."""
        # Simplest: fixed volume from config
        volume = self.cfg.default_volume
        
        # Optional: scale by ML size hint
        size_hint = signal.get('size_hint', 1.0)
        volume *= size_hint
        
        return volume
    
    def _round_volume(self, volume: float, symbol_info) -> float:
        step = symbol_info.volume_step
        min_vol = symbol_info.volume_min
        max_vol = symbol_info.volume_max
        rounded = round(volume / step) * step
        rounded = max(min_vol, min(rounded, max_vol))
        return round(rounded, 8)
    
    def _close_opposite(self, symbol: str, new_direction: int):
        """Close any open bridge positions on the same symbol with opposite direction."""
        for pos in self.get_positions():
            if pos['symbol'] != symbol:
                continue
            pos_dir = 1 if pos['type'] == mt5.POSITION_TYPE_BUY else -1
            if pos_dir != new_direction:
                self._close_position(pos['ticket'])
    
    def _close_position(self, ticket: int):
        pos = next((p for p in mt5.positions_get(ticket=ticket)), None)
        if pos is None:
            return
        tick = mt5.symbol_info_tick(pos.symbol)
        if pos.type == mt5.POSITION_TYPE_BUY:
            order_type = mt5.ORDER_TYPE_SELL
            price = tick.bid
        else:
            order_type = mt5.ORDER_TYPE_BUY
            price = tick.ask
        
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "position": ticket,
            "symbol": pos.symbol,
            "volume": pos.volume,
            "type": order_type,
            "price": price,
            "deviation": self.cfg.max_slippage_points,
            "magic": self.cfg.magic_number,
            "comment": "QS:close",
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        mt5.order_send(request)
    
    def _report_fill(self, signal_id: str, status: str, **kwargs) -> dict:
        """Report execution back to VPS."""
        payload = {
            'signal_id': signal_id,
            'status': status,
            'timestamp': datetime.utcnow().isoformat(),
            **kwargs,
        }
        try:
            self.session.post(
                f"{self.cfg.vps_rest_url}/inference/fill",
                json=payload, timeout=5,
            )
        except Exception as e:
            logger.error(f"Failed to report fill: {e}")
        return payload
    
    # ============ WEBSOCKET LOOP ============
    async def run_forever(self):
        backoff = 1.0
        while self._running:
            try:
                logger.info(f"Connecting to {self.cfg.vps_ws_url}")
                async with websockets.connect(
                    f"{self.cfg.vps_ws_url}?token={self.cfg.api_key}",
                    ping_interval=30,
                    ping_timeout=10,
                ) as ws:
                    logger.info("WebSocket connected")
                    backoff = 1.0
                    async for msg in ws:
                        try:
                            data = json.loads(msg)
                            await self._handle_message(ws, data)
                        except json.JSONDecodeError:
                            logger.warning(f"Bad message: {msg[:200]}")
                        except Exception as e:
                            logger.exception(f"Handler error: {e}")
            except (websockets.ConnectionClosed, ConnectionError) as e:
                logger.warning(f"WS disconnected: {e}")
            except Exception as e:
                logger.exception(f"WS error: {e}")
            finally:
                if self._running:
                    wait = min(backoff, 60)
                    logger.info(f"Reconnecting in {wait}s")
                    await asyncio.sleep(wait)
                    backoff *= 2
    
    async def _handle_message(self, ws, data: dict):
        msg_type = data.get('type')
        if msg_type == 'signal':
            payload = data['payload']
            logger.info(f"Signal received: {payload.get('strategy')} "
                        f"dir={payload.get('direction')}")
            loop = asyncio.get_event_loop()
            fill = await loop.run_in_executor(None, self.execute_signal, payload)
            if fill:
                await ws.send(json.dumps({
                    'type': 'ack',
                    'signal_id': payload.get('id'),
                    'status': fill.get('status'),
                }))
        elif msg_type == 'heartbeat':
            logger.debug("heartbeat")
        elif msg_type == 'kill_switch':
            logger.warning("KILL SWITCH received — stopping trading")
            self.cfg.kill_switch = True


# ============ MAIN ============
def main():
    import yaml
    import sys
    from pathlib import Path
    
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    )
    
    config_path = Path(sys.argv[1] if len(sys.argv) > 1 else 'config.yaml')
    with open(config_path) as f:
        cfg_dict = yaml.safe_load(f)
    
    cfg = BridgeConfig(**cfg_dict)
    bridge = MT5Bridge(cfg)
    
    try:
        bridge.connect_mt5()
        asyncio.run(bridge.run_forever())
    except KeyboardInterrupt:
        logger.info("Interrupted, shutting down")
    finally:
        bridge.shutdown()


if __name__ == '__main__':
    main()