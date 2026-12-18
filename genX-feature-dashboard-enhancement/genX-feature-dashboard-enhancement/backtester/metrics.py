# backtester/metrics.py
import pandas as pd
import numpy as np
import json
from datetime import datetime

class PerformanceMetrics:
    @staticmethod
    def calculate(backtester):
        trades_df = pd.DataFrame(backtester.trades)
        
        # Ensure exit_date column
        if 'exit_date' not in trades_df.columns:
            trades_df['exit_date'] = None
        
        closed = trades_df[trades_df['exit_date'].notna()]

        # Default return for no trades
        default_report = {
            'total_trades': 0,
            'win_rate': 0,
            'profit_factor': 0,
            'total_pnl': 0,
            'avg_win': 0,
            'avg_loss': 0,
            'win_loss_ratio': 0,
            'max_drawdown': 0,
            'sharpe_ratio': 0,
            'return_pct': 0,
            'trades_df': trades_df,
            'trade_dna': [],
            'equity_df': pd.DataFrame(backtester.equity_curve)
        }

        if len(closed) == 0:
            return default_report

        total = len(closed)
        wins = closed[closed['pnl'] > 0]
        losses = closed[closed['pnl'] < 0]
        win_rate = len(wins) / total if total > 0 else 0
        total_pnl = closed['pnl'].sum()
        gross_profit = wins['pnl'].sum() if not wins.empty else 0
        gross_loss = abs(losses['pnl'].sum()) if not losses.empty else 0
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else np.inf
        avg_win = wins['pnl'].mean() if not wins.empty else 0
        avg_loss = losses['pnl'].mean() if not losses.empty else 0
        win_loss_ratio = abs(avg_win / avg_loss) if avg_loss != 0 else 0

        equity_df = pd.DataFrame(backtester.equity_curve)
        if len(equity_df) > 0:
            equity_df['drawdown'] = equity_df['equity'] / equity_df['equity'].cummax() - 1
            max_drawdown = equity_df['drawdown'].min()
            equity_df['returns'] = equity_df['equity'].pct_change()
            sharpe = (equity_df['returns'].mean() / (equity_df['returns'].std() + 1e-10)) * np.sqrt(252)
        else:
            max_drawdown = 0
            sharpe = 0

        return_pct = (backtester.cash - backtester.initial_capital) / backtester.initial_capital * 100

        # Build trade DNA
        trade_dna = []
        for _, trade in closed.iterrows():
            holding_bars = 0
            if trade['entry_date'] and trade['exit_date']:
                try:
                    diff = pd.to_datetime(trade['exit_date']) - pd.to_datetime(trade['entry_date'])
                    holding_bars = diff.total_seconds() / 60
                except:
                    pass
            dna_entry = {
                'entry_date': trade['entry_date'],
                'exit_date': trade['exit_date'],
                'direction': trade['type'],
                'entry_price': trade['entry_price'],
                'exit_price': trade['exit_price'],
                'volume': trade['volume'],
                'pnl': trade['pnl'],
                'reason': trade['reason'],
                'holding_bars': holding_bars,
                'confidence': trade.get('confidence', 50),
                'signal_reason': trade.get('signal_reason', ''),
                'trade_duration_minutes': holding_bars,
                'entry_exit_spread': abs(trade['exit_price'] - trade['entry_price']),
                'pnl_per_unit': trade['pnl'] / trade['volume'] if trade['volume'] > 0 else 0,
                'is_winner': trade['pnl'] > 0,
                'profit_pct': (trade['pnl'] / (trade['entry_price'] * trade['volume'])) * 100 if trade['volume'] > 0 and trade['entry_price'] > 0 else 0,
            }
            if hasattr(backtester, 'dna_context') and backtester.dna_context:
                dna_entry['dna_context'] = backtester.dna_context
            trade_dna.append(dna_entry)

        return {
            'total_trades': total,
            'win_rate': win_rate * 100,
            'profit_factor': profit_factor,
            'total_pnl': total_pnl,
            'avg_win': avg_win,
            'avg_loss': avg_loss,
            'win_loss_ratio': win_loss_ratio,
            'max_drawdown': max_drawdown * 100,
            'sharpe_ratio': sharpe,
            'return_pct': return_pct,
            'trades_df': closed,
            'trade_dna': trade_dna,
            'equity_df': equity_df
        }
    @staticmethod
    def append_trades_to_database(trades_df, strategy_name, symbol, timeframe, output_dir="research_data"):
        """Append trades to research_data/trades.jsonl (deduplicated by ticket)."""
        import warnings
        warnings.warn(
            "backtester.metrics._append_trades_to_db is deprecated; "
            "backtest data is read from CSVs via backtest_loader.",
            DeprecationWarning,
            stacklevel=2,
        )
        
        import os, json, uuid
        os.makedirs(output_dir, exist_ok=True)
        trades_file = os.path.join(output_dir, "trades.jsonl")

        if trades_df is None or len(trades_df) == 0:
            return 0

        # Load existing tickets
        existing_tickets = set()
        if os.path.exists(trades_file):
            with open(trades_file, 'r') as f:
                for line in f:
                    try:
                        t = json.loads(line.strip())
                        if 'ticket' in t:
                            existing_tickets.add(t['ticket'])
                    except:
                        continue

        count = 0
        with open(trades_file, 'a') as f:
            for idx, trade in trades_df.iterrows():
                trade_dict = trade.to_dict()

                # Rename for consistency with live trades
                if 'entry_date' in trade_dict:
                    trade_dict['entry_time'] = str(trade_dict.pop('entry_date'))
                if 'exit_date' in trade_dict:
                    trade_dict['exit_time'] = str(trade_dict.pop('exit_date'))
                if 'type' in trade_dict:
                    trade_dict['action'] = trade_dict.pop('type')
                if 'Direction' in trade_dict:
                    trade_dict['action'] = trade_dict.pop('Direction')

                # Generate a synthetic ticket for backtest trades (since they don't have one)
                unique_id = f"BT_{strategy_name}_{symbol}_{timeframe}_{uuid.uuid4().hex[:8]}"
                trade_dict['ticket'] = unique_id

                # Add metadata
                trade_dict['strategy'] = strategy_name
                trade_dict['symbol'] = symbol
                trade_dict['timeframe'] = timeframe
                trade_dict['source'] = 'backtest'
                trade_dict['status'] = 'closed'
                trade_dict['close_reason'] = trade_dict.get('reason', 'backtest')
                trade_dict['lot'] = trade_dict.get('volume', 0.01)

                # Convert numpy types to native Python
                for k, v in list(trade_dict.items()):
                    if hasattr(v, 'item'):
                        trade_dict[k] = v.item()
                    elif pd.isna(v) if isinstance(v, float) else False:
                        trade_dict[k] = None

                json.dump(trade_dict, f, default=str)
                f.write('\n')
                count += 1

        return count

    @staticmethod
    def save_report(report, strategy_name, symbol, timeframe='M5', output_dir="backtest_reports"):
        """Save all report files safely with timeframe in filename."""
        import os
        os.makedirs(output_dir, exist_ok=True)
        
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base_filename = f"{strategy_name}_{symbol}_{timeframe}_{timestamp}"
        
        # --- 1. Trade Log (CSV) ---
        trade_file = None
        if len(report.get('trades_df', pd.DataFrame())) > 0:
            trades = report['trades_df'].copy()
            columns = ['entry_date', 'exit_date', 'type', 'entry_price', 'exit_price', 
                       'volume', 'pnl', 'reason']
            existing_cols = [c for c in columns if c in trades.columns]
            trades = trades[existing_cols]
            trades = trades.rename(columns={
                'type': 'Direction',
                'entry_price': 'Entry Price',
                'exit_price': 'Exit Price',
                'volume': 'Volume',
                'pnl': 'PnL',
                'reason': 'Reason'
            })
            trade_file = f"{output_dir}/{base_filename}_trades.csv"
            trades.to_csv(trade_file, index=False)
            print(f"  💾 Trade log saved: {trade_file}")
        
        # --- 2. Trade DNA (JSON) ---
        dna_file = None
        if len(report.get('trade_dna', [])) > 0:
            dna_file = f"{output_dir}/{base_filename}_trade_dna.json"
            with open(dna_file, 'w') as f:
                json.dump(report['trade_dna'], f, indent=2, default=str)
            print(f"  💾 Trade DNA saved: {dna_file}")
        
        # --- 3. Summary (CSV) ---
        summary = {
            'strategy': strategy_name,
            'symbol': symbol,
            'timeframe': timeframe,
            'total_trades': report.get('total_trades', 0),
            'win_rate': report.get('win_rate', 0),
            'profit_factor': report.get('profit_factor', 0),
            'total_pnl': report.get('total_pnl', 0),
            'avg_win': report.get('avg_win', 0),
            'avg_loss': report.get('avg_loss', 0),
            'win_loss_ratio': report.get('win_loss_ratio', 0),
            'max_drawdown': report.get('max_drawdown', 0),
            'sharpe_ratio': report.get('sharpe_ratio', 0),
            'return_pct': report.get('return_pct', 0),
            'timestamp': timestamp
        }
        summary_df = pd.DataFrame([summary])
        summary_file = f"{output_dir}/{base_filename}_summary.csv"
        summary_df.to_csv(summary_file, index=False)
        print(f"  💾 Summary saved: {summary_file}")
        
        # --- 4. Equity Curve (CSV) ---
        eq_file = None
        if len(report.get('equity_df', pd.DataFrame())) > 0:
            eq_file = f"{output_dir}/{base_filename}_equity.csv"
            report['equity_df'].to_csv(eq_file, index=False)
            print(f"  💾 Equity curve saved: {eq_file}")
        # --- 5. Append to Research Database ---
        try:
            if 'trades_df' in report and len(report['trades_df']) > 0:
                appended = PerformanceMetrics.append_trades_to_database(
                    report['trades_df'],
                    strategy_name,
                    symbol,
                    timeframe,
                )
                print(f"  📊 Appended {appended} trades to research DB")
        except Exception as e:
            print(f"  ⚠️ Could not append to research DB: {e}")
        return {
            'trade_file': trade_file,
            'dna_file': dna_file,
            'summary_file': summary_file,
            'eq_file': eq_file
        }